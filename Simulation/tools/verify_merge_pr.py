"""The merge gate (tools/merge_pr.py) against a made-up GitHub (pure tier, no network, under a second).

The replay uses the real times and SHAs of #78 and #79 (2026-12-26, Taipei), plus the verdict line that reviews did not have then.
"""
import contextlib
import copy
import io
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import merge_pr  # noqa: E402
from tools.verify_all import REGISTRY, SCANS_REPOSITORY  # noqa: E402

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

OLD_MAIN = '505e3b29776446cd07675112b65cbc1d24ccc160'  # main when #79 was tested and reviewed
NEW_MAIN = '0345224314fc3e3df205e39eb5eb05e799bb524a'  # main after #78
HEAD = '04dea8eb61ca4e4b1dfe271a089808b7fbbc2721'      # #79
OTHER = 'f' * 40


def verdict(word='通過', head=HEAD, main=OLD_MAIN):
    return f'BASTION-VERDICT: {word} head={head} main={main}\r\n\n檢查結果'


def review(at, body, commit=HEAD, state='COMMENTED', edited=None, inline=()):
    return dict(state=state, submittedAt=at, lastEditedAt=edited, body=body, commit=dict(oid=commit), comments=dict(nodes=[dict(lastEditedAt=e) for e in inline]))


def comment(at, body='', edited=None):
    return dict(createdAt=at, lastEditedAt=edited, body=body)


def newest(items):
    """Like GitHub: at most the last 100, and how many there really are."""
    return dict(totalCount=len(items), nodes=items[-100:])


def ran(name, conclusion='SUCCESS', at='2026-12-25T22:03:24Z', status='COMPLETED'):
    return dict(__typename='CheckRun', name=name, status=status, conclusion=conclusion, completedAt=at)


BILLING = ('The job was not started because recent account payments have failed or your spending limit needs to be increased. '
           "Please check the 'Billing & plans' section in your settings")  # the real annotation of 2026-12-27


def attempt(name, conclusion='success', note=None, steps=5):
    """One run of a job, as the REST API tells it; earlier attempts are listed too."""
    return dict(name=name, conclusion=conclusion, note=note, steps=steps)


def lab_status(state='SUCCESS', at='2026-12-25T22:10:00Z'):
    return dict(__typename='StatusContext', context='lab-checks', state=state, createdAt=at, description='PASS 6/6 steps')


class GitHub:
    """Holds one PR. `on_read` and `on_merge` change the state at that moment, like another person would."""

    def __init__(self, main=OLD_MAIN, behind=0, on_read=None, on_merge=None, merge_error=None):
        self.main, self.behind, self.on_read, self.on_merge, self.merge_error = main, behind, on_read or {}, on_merge, merge_error
        self.reads, self.merges, self.deleted, self.delete_error = 0, [], [], None
        self.refs = {'main': (NEW_MAIN, 0), 'feature': (HEAD, 0)}  # tip, commits that main does not have
        self.open, self.pages = [], 1                                 # other open PRs: (number, head, base)
        self.pr = dict(state='OPEN', isDraft=False, baseRefName='main', headRefName='feature', isCrossRepository=False, headRefOid=HEAD, mergeable='MERGEABLE', reviewDecision=None, mergeCommit=None,
                       reviews=dict(nodes=[review('2026-12-25T22:17:02Z', verdict())]), comments=dict(nodes=[]))
        self.checks = [ran('repository-policy', at='2026-12-25T21:58:24Z'), ran('verify-pure')]
        self.attempts = [attempt('repository-policy'), attempt('verify-pure')]
        self.statuses = {}                                            # SHA: the commit statuses posted on it
        self.workflow, self.runs = 'active', 1                         # of repository-checks.yml; runs of it on the head

    def __call__(self, *args):
        if args[:2] == ('pr', 'merge'):
            self.merges.append(args)
            if self.on_merge:
                self.on_merge(self)
            if self.merge_error != 'not merged':
                tree = 'tree-of-head' if not self.behind else 'tree-of-both'
                self.pr.update(state='MERGED', mergeCommit=dict(oid='c' * 40, tree=dict(oid=tree), parents=dict(nodes=[dict(oid=self.main), dict(oid=HEAD)])))
            if self.merge_error:
                raise merge_pr.GitHubError(self.merge_error)
            return ''
        if args[0] == 'api' and args[1].startswith('repos/'):
            path = args[1].split('?')[0].split('/')[3:]
            if path[:2] == ['actions', 'workflows']:
                assert path[2] == 'repository-checks.yml', args
                if path[3:] == ['runs']:
                    assert f'head_sha={self.pr["headRefOid"]}' in args[1], args
                    return merge_pr.json.dumps(dict(total_count=self.runs))
                return merge_pr.json.dumps(dict(state=self.workflow))
            if path[0] == 'commits':
                assert path[1] == self.pr['headRefOid'] and 'filter=all' in args[1], args
                runs = [dict(id=i, name=a['name'], status='completed', conclusion=a['conclusion'], output=dict(annotations_count=int(bool(a['note'])))) for i, a in enumerate(self.attempts)]
                return merge_pr.json.dumps(dict(total_count=len(runs), check_runs=runs))
            if path[0] == 'check-runs':
                return merge_pr.json.dumps([dict(annotation_level='failure', message=self.attempts[int(path[1])]['note'])])
            assert path[:2] == ['actions', 'jobs'], args
            return merge_pr.json.dumps(dict(steps=[{}] * self.attempts[int(path[2])]['steps']))
        assert args[:2] == ('api', 'graphql'), args
        given = dict(a.split('=', 1) for a in args[3::2])
        if given['query'] == merge_pr.DELETE:
            if self.delete_error:
                raise merge_pr.GitHubError(self.delete_error)
            self.deleted.append((given['ref'], given['oid'])); return '{}'
        if given['query'] == merge_pr.BRANCHES:
            names = sorted(self.refs); page = int(given.get('after', 0)); size = -(-len(names) // self.pages)
            nodes = [dict(name=n, target=dict(oid=self.refs[n][0]), compare=dict(behindBy=self.refs[n][1])) for n in names[page * size:(page + 1) * size]]
            prs = [dict(number=n, headRefName=h, baseRefName=b) for n, h, b in self.open]
            return merge_pr.json.dumps(dict(data=dict(repository=dict(id='R', defaultBranchRef=dict(name='main'), pullRequests=dict(totalCount=len(prs), nodes=prs),
                                                                      refs=dict(nodes=nodes, pageInfo=dict(hasNextPage=page + 1 < self.pages, endCursor=str(page + 1)))))))
        self.reads += 1
        self.on_read.get(self.reads, lambda g: None)(self)
        checks = (self.checks or []) + self.statuses.get(self.pr['headRefOid'], [])
        commit = dict(oid=self.pr['headRefOid'], tree=dict(oid='tree-of-head'), statusCheckRollup=dict(contexts=dict(totalCount=len(checks), nodes=checks)) if checks else None)
        compare = dict(behindBy=self.behind, headTarget=dict(oid=self.pr['headRefOid']))
        return merge_pr.json.dumps(dict(data=dict(repository=dict(ref=dict(target=dict(oid=self.main), compare=compare), pullRequest=dict(self.pr, reviews=newest([dict(r, comments=newest(r['comments']['nodes'])) for r in self.pr['reviews']['nodes']]),
                                                                                                  comments=newest(self.pr['comments']['nodes']), commits=dict(nodes=[dict(commit=commit)]))))))


def gate(github, merge=True, **options):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = merge_pr.run(79, merge, github, wait=lambda s: None, **options)
    return code, out.getvalue()


def refused(github, *words, **options):
    code, out = gate(github, **options)
    assert code == 1 and not github.merges and not github.deleted, (code, github.merges, github.deleted, out)
    assert all(w in out for w in words) and out.count('拒絕：') == len(words), out


def after_78(github):
    github.main, github.behind = NEW_MAIN, 17


def with_pr(**change):
    g = GitHub(); g.pr.update(change); return g


def with_reviews(*reviews):
    g = GitHub(); g.pr['reviews']['nodes'] = list(reviews); return g


def check_replay_79():
    refused(GitHub(NEW_MAIN, 17), '沒有包含目前的 main（0345224）', '審查時的 main 是 505e3b2')  # 06:17:54, when it was merged
    g = GitHub(NEW_MAIN, 17)                                                                         # 06:18:01, after the correction
    g.pr['reviews']['nodes'] = [review('2026-12-25T22:17:02Z', '**已被取代**' + verdict(), edited='2026-12-25T22:18:02Z'), review('2026-12-25T22:18:01Z', verdict('需修改', main=NEW_MAIN))]
    refused(g, '沒有包含目前的 main', '結論是「需修改」', '結論之後被改過')
    # Without the check, everything else about #79 looked right, so it would have been merged: the replay depends on that check alone.
    original = merge_pr.check_main_current; merge_pr.check_main_current = lambda s, v: []
    try:
        g = GitHub(NEW_MAIN, 17); code, _ = gate(g)
        assert g.merges and code == 3, (code, g.merges)
    finally:
        merge_pr.check_main_current = original


def check_passes():
    g = GitHub(); code, out = gate(g, merge=False)
    assert code == 0 and not g.merges and not g.deleted and '沒有合併' in out, out
    g = GitHub(); code, out = gate(g)
    assert code == 0 and g.reads == 3, (code, g.reads, out)
    assert g.merges == [('pr', 'merge', '79', '--repo', 'LJY-0702/BASTION', '--merge', '--match-head-commit', HEAD)], g.merges
    assert g.deleted == [('refs/heads/feature', HEAD)], g.deleted


def check_main_moves_between_reads():
    refused(GitHub(on_read={2: after_78}), '沒有包含目前的 main', '審查時的 main')


def check_main_moves_while_merging():
    g = GitHub(on_merge=after_78); code, out = gate(g)
    assert code == 3 and not g.deleted and '不是測試過的內容' in out, (code, out)


def check_ci():
    policy, pure = GitHub().checks
    for checks, words in (([policy], ['沒有必要的檢查 verify-pure']), (None, ['沒有必要的檢查 repository-policy', '沒有必要的檢查 verify-pure']),
                          ([policy, ran('verify-pure', 'FAILURE')], ['verify-pure 沒有成功（FAILURE）']), ([policy, ran('verify-pure', 'SKIPPED')], ['verify-pure 沒有成功（SKIPPED）']),
                          ([policy, pure, ran('extra', 'FAILURE')], ['extra 沒有成功']),
                          ([policy, ran('verify-pure', None, None, 'IN_PROGRESS')], ['沒有成功（IN_PROGRESS）', '審查結論比 CI 結果早']),
                          ([policy, ran('verify-pure', at='2026-12-25T22:17:30Z')], ['審查結論比 CI 結果早'])):
        g = GitHub(); g.checks = checks; refused(g, *words)


def check_reviews():
    good, late = review('2026-12-25T22:17:02Z', verdict()), '2026-12-25T22:18:01Z'
    refused(with_pr(headRefOid=OTHER), '審查之後又有新的 commit')                                    # stale SHA
    refused(with_reviews(good, review(late, verdict('需修改'))), '結論是「需修改」')                  # later correction
    refused(with_reviews(review(late, verdict('需修改')), good), '結論是「需修改」')                  # same, listed in another order
    missing = '第一行不是 BASTION-VERDICT'
    for body in ('獨立審查結論：通過', '', verdict() + '\n' + verdict('需修改'), verdict(head=HEAD[:7])):
        refused(with_reviews(review(late, body)), missing)
        refused(with_reviews(good, review(late, body)), missing)                                     # an earlier pass does not help
    refused(with_reviews(), '沒有任何審查')
    refused(with_reviews(good, review(None, '')), '還沒送出的審查')
    refused(with_reviews(review(late, verdict(), edited=late)), '結論之後被改過')
    refused(with_reviews(review(late, verdict(), state='DISMISSED')), '狀態是 DISMISSED')
    code, out = gate(with_reviews(review('2026-12-25T22:10:00Z', verdict('需修改')), good), merge=False)
    assert code == 0, out                                                                            # fixed, then passed


def check_verdict_first_line():
    """Only the very first line counts, so an example inside any markup is never a verdict."""
    line, missing, at = verdict().split('\r')[0], '第一行不是 BASTION-VERDICT', '2026-12-25T22:17:02Z'
    for body in (line, line + '\n', line + '\r\n內文'):
        code, out = gate(with_reviews(review(at, body)), merge=False); assert code == 0, (body, out)
    examples = ['```\n{}\n```', '~~~\n{}\n~~~', '> {}', '>\n{}', '<pre>\n{}\n</pre>', '<pre>{}</pre>', '<blockquote>\n{}\n</blockquote>', '<code>\n{}\n</code>', '<code>{}</code>', '`{}`',
                '<!--\n{}\n-->', '範例如下：\n\n<pre>\n{}\n</pre>', '結論\n{}', '\n{}', ' {}', '\t{}', '\ufeff{}', '{} 但是', '{} ']
    for example in examples:
        refused(with_reviews(review(at, example.format(line))), missing)
    for second in (line, line.replace('通過', '需修改'), 'BASTION-VERDICT', '```\n' + line + '\n```', '> ' + line):
        refused(with_reviews(review(at, line + '\n\n' + second)), missing)


def check_later_text():
    """Anything written or edited after the pass may withdraw it."""
    before, at, late = '2026-12-25T22:10:00Z', '2026-12-25T22:17:02Z', '2026-12-25T22:18:01Z'; good = review(at, verdict())
    comments = lambda *c: with_pr(comments=dict(nodes=list(c)))  # noqa: E731
    refused(comments(comment(late, '更正：需修改')), '結論之後有新留言')
    refused(comments(comment(late, '撤回前面的結論')), '結論之後有新留言')
    refused(comments(comment(late, '更正：需修改'), *[comment(late) for _ in range(100)]), '結論之後有新留言', '沒有全部讀到')
    refused(comments(*[comment(before) for _ in range(101)]), '沒有全部讀到')
    refused(comments(comment(before, '更正：需修改', edited=late)), '結論之後被改過')
    refused(with_reviews(review(before, '更正：需修改', edited=late), good), '結論之後被改過')
    refused(with_reviews(review(before, '', inline=[None, late]), good), '結論之後被改過')
    refused(with_reviews(*[review(before, '')] * 100, good), '沒有全部讀到')
    refused(with_reviews(review(before, '', inline=[None] * 101), good), '沒有全部讀到')
    g = with_reviews(review(before, verdict('需修改'), edited=before, inline=[before]), good); g.pr['comments']['nodes'] = [comment(before, '已修正', edited=before)]
    code, out = gate(g, merge=False); assert code == 0, out


def check_pr_state():
    for change, word in ((dict(state='CLOSED'), '不是開啟狀態'), (dict(isDraft=True), '草稿'), (dict(baseRefName='other'), '不是 main'),
                         (dict(mergeable='CONFLICTING'), '沒有確認可以合併'), (dict(mergeable='UNKNOWN'), '沒有確認可以合併'), (dict(reviewDecision='CHANGES_REQUESTED'), '要求修改')):
        refused(with_pr(**copy.deepcopy(change)), word)


def check_gh_errors():
    code, out = gate(GitHub(merge_error='not merged')); assert code == 2 and 'PR 沒有合併' in out, (code, out)
    code, out = gate(GitHub(merge_error='answer lost')); assert code == 0 and 'gh 回報錯誤' in out, (code, out)


def check_branch_kept():
    """After a correct merge the branch stays, with a warning and exit code 0, whenever deleting it could lose or break something."""
    def moved(g): g.refs['feature'] = (OTHER, 0)
    def not_in_main(g): g.refs['feature'] = (HEAD, 2)
    def other_head(g): g.open = [(90, 'feature', 'main')]
    def other_base(g): g.open = [(91, 'stacked', 'feature')]
    def fork(g): g.pr['isCrossRepository'] = True
    def is_main(g): g.pr['headRefName'] = 'main'; g.refs['main'] = (HEAD, 0)
    def error(g): g.delete_error = 'beforeOid does not match'
    for change, word in ((moved, '又移動到 fffffff'), (not_in_main, '2 個 commit 不在 main'), (other_head, '#90'), (other_base, '#91'), (fork, '別的 repo'), (is_main, '是 main'), (error, 'beforeOid')):
        g = GitHub(); change(g); code, out = gate(g)
        assert code == 0 and g.merges and not g.deleted and '警告' in out and word in out, (change.__name__, code, g.deleted, out)
    g = GitHub(); del g.refs['feature']; code, out = gate(g)
    assert code == 0 and not g.deleted and '已經不在' in out and '警告' not in out, out


def check_leftover_branches():
    for pages in (1, 3):
        g = GitHub(); g.pages = pages; g.open = [(66, 'busy', 'main'), (91, 'stacked', 'base')]
        g.refs.update({n: (OTHER, 0) for n in ('busy', 'stacked', 'base', 'old')}, unmerged=(OTHER, 1))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = merge_pr.leftover_branches(g)
        assert code == 0 and not g.deleted and [x.split()[1] for x in out.getvalue().splitlines()[:-1]] == ['feature', 'old'], out.getvalue()


def no_minutes(status='SUCCESS'):
    """Both GitHub checks failed to start for the billing reason, and the lab PC posted `status` on the head."""
    g = GitHub(); g.checks = [ran('repository-policy', 'FAILURE'), ran('verify-pure', 'FAILURE')]
    g.attempts = [attempt(n, 'failure', BILLING, 0) for n in merge_pr.REQUIRED_CHECKS]
    g.statuses = {HEAD: [lab_status(status)]} if status else {}
    return g


def check_lab_checks_replace_unstarted():
    g = no_minutes(); code, out = gate(g, lab=True)
    assert code == 0 and g.merges, out
    assert all(f'略過 GitHub 檢查 {n}' in out for n in merge_pr.REQUIRED_CHECKS) and 'PASS 6/6 steps' in out, out
    # one job passed on GitHub before the minutes ran out: only the other one is skipped
    g = no_minutes(); g.checks[0] = ran('repository-policy'); g.attempts[0] = attempt('repository-policy')
    code, out = gate(g, lab=True)
    assert code == 0 and '略過 GitHub 檢查 verify-pure' in out and '略過 GitHub 檢查 repository-policy' not in out, out
    # nothing to skip: the option changes nothing and needs no lab status
    code, out = gate(GitHub(), lab=True)
    assert code == 0 and '沒有略過任何 GitHub 檢查' in out, out


def check_lab_checks_only_with_the_option():
    refused(no_minutes(), 'repository-policy 沒有成功（FAILURE）', 'verify-pure 沒有成功（FAILURE）')
    g = GitHub(); g.statuses = {HEAD: [lab_status('FAILURE')]}
    refused(g, 'lab-checks 沒有成功（FAILURE）')                        # a failed lab run blocks also with green GitHub checks


def check_lab_checks_missing_wrong_sha_or_failed():
    both = ['repository-policy 沒有成功', 'verify-pure 沒有成功']
    refused(no_minutes(None), '沒有成功的 lab-checks', *both, lab=True)
    g = no_minutes(None); g.statuses = {OTHER: [lab_status()]}           # posted on another commit
    refused(g, '沒有成功的 lab-checks', *both, lab=True)
    for state in ('FAILURE', 'PENDING', 'ERROR'):
        refused(no_minutes(state), '沒有成功的 lab-checks', f'lab-checks 沒有成功（{state}）', *both, lab=True)
    g = no_minutes(); g.statuses = {HEAD: [lab_status(at='2026-12-25T22:17:30Z')]}
    refused(g, '審查結論比 CI 結果早', lab=True)


def check_lab_checks_never_over_a_real_failure():
    real = '檢查 verify-pure 真的跑過而且沒有成功'
    for bad in (attempt('verify-pure', 'failure'), attempt('verify-pure', 'failure', BILLING, 3),   # ran; a printed line is not GitHub's note
                attempt('verify-pure', 'failure', 'Process completed with exit code 1.', 0), attempt('verify-pure', 'cancelled')):
        g = no_minutes(); g.attempts[1] = bad
        refused(g, real, 'verify-pure 沒有成功', lab=True)
    g = no_minutes(); g.attempts.append(attempt('verify-pure', 'failure'))     # an earlier attempt that GitHub's summary no longer shows
    refused(g, real, 'verify-pure 沒有成功', lab=True)
    g = no_minutes(); g.checks.append(ran('extra', 'FAILURE'))
    refused(g, '檢查 extra 沒有成功', lab=True)
    g = no_minutes(); del g.checks[1], g.attempts[1]                          # never asked to run is not "failed to start"
    refused(g, '沒有必要的檢查 verify-pure', lab=True)
    g = no_minutes(); g.checks[1] = ran('verify-pure', 'SKIPPED'); g.attempts[1] = attempt('verify-pure', 'skipped', steps=0)
    refused(g, 'verify-pure 沒有成功（SKIPPED）', lab=True)


def disabled(status='SUCCESS'):
    """The workflows are switched off by hand (every push sent a mail): the head has no run at all."""
    g = GitHub(); g.checks, g.attempts, g.workflow, g.runs = [], [], 'disabled_manually', 0
    g.statuses = {HEAD: [lab_status(status)]} if status else {}
    return g


def check_lab_checks_with_the_workflow_disabled():
    g = disabled(); code, out = gate(g, lab=True)
    assert code == 0 and g.merges, out
    assert all(f'略過 GitHub 檢查 {n}（repository-checks.yml 已手動停用' in out for n in merge_pr.REQUIRED_CHECKS), out
    missing = ['沒有必要的檢查 repository-policy', '沒有必要的檢查 verify-pure']
    refused(disabled(), *missing)                                                       # not without the option
    refused(disabled(None), '沒有成功的 lab-checks', *missing, lab=True)
    for change in (dict(workflow='active'), dict(workflow='disabled_inactivity'), dict(runs=1)):
        g = disabled(); vars(g).update(change)
        refused(g, *missing, lab=True)
    g = disabled(); g.checks = [ran('verify-pure', 'FAILURE')]; g.attempts = [attempt('verify-pure', 'failure')]
    refused(g, '真的跑過而且沒有成功', 'verify-pure 沒有成功', lab=True)


def check_skipped_while_draft():
    """verify-pure does not run on a draft: the skipped run stays beside the real one, which decides."""
    policy, pure = GitHub().checks
    g = GitHub(); g.checks = [policy, ran('verify-pure', 'SKIPPED', '2026-12-25T21:00:00Z'), pure]
    code, out = gate(g, merge=False); assert code == 0, out
    g.checks[2] = ran('verify-pure', 'FAILURE'); refused(g, 'verify-pure 沒有成功（FAILURE）')
    # anyone with write access can post a commit status with a job's name: it is not the run that decides
    g.checks = [policy, ran('verify-pure', 'SKIPPED', '2026-12-25T21:00:00Z'), dict(__typename='StatusContext', context='verify-pure', state='SUCCESS', createdAt='2026-12-25T22:00:00Z')]
    refused(g, 'verify-pure 沒有成功（SKIPPED）')


def check_workflow():
    """The gate waits for the real job names, and main is tested after every merge."""
    text = (ROOT.parent / '.github/workflows/repository-checks.yml').read_text(encoding='utf-8')
    jobs = re.findall(r'^  ([\w-]+):$', text.split('\njobs:\n')[1], re.M)
    assert tuple(jobs) == merge_pr.REQUIRED_CHECKS, jobs
    for event in ('pull_request', 'push'):
        assert re.search(rf'^  {event}:\n    branches: \[main\]$', text, re.M), event
    assert re.search(r"^  verify-pure:\n    if: github.event_name != 'pull_request' \|\| !github.event.pull_request.draft$", text, re.M)
    assert re.search(r'^    types: \[opened, synchronize, reopened, ready_for_review\]$', text, re.M)
    assert 'github.event.pull_request.base.sha || github.event.before' in text and 'github.event.pull_request.head.sha || github.sha' in text
    known = {e['name'] for e in REGISTRY if e['tier'] == 'pure'}
    assert set(SCANS_REPOSITORY) <= known, set(SCANS_REPOSITORY) - known


def main():
    failed = []
    for name, check in [(n[6:], f) for n, f in globals().items() if n.startswith('check_')]:
        try:
            check(); print(f'PASS {name}')
        except Exception as error:
            failed.append(name); print(f'FAIL {name}: {type(error).__name__}: {error}')
    print(f'FAIL verify_merge_pr: {", ".join(failed)}' if failed else 'PASS verify_merge_pr')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
