"""合併 PR 的唯一入口（規則見 06 第 3 節）。預設只檢查；加 --merge 才合併。

用法：
    python -B Simulation/tools/merge_pr.py <PR 編號>            只檢查，列出不能合併的原因
    python -B Simulation/tools/merge_pr.py <PR 編號> --merge    重讀一次 GitHub，全部成立才用 merge commit 合併，再刪除遠端分支
    python -B Simulation/tools/merge_pr.py <PR 編號> --lab-checks  GitHub 因帳務沒有啟動（或 workflow 已手動停用）的檢查，改看 head 上的 lab-checks 狀態
    python -B Simulation/tools/merge_pr.py --leftover-branches     只列出已全部進 main、沒有開啟中 PR 的遠端分支，不刪除

審查結論必須是 PR review，內文第一行就是結論，前後不能有其他字，這個標記也不能再出現（SHA 都是完整 40 碼）：
    BASTION-VERDICT: 通過 head=<審查的 SHA> main=<審查時的 main SHA>
    BASTION-VERDICT: 需修改 head=<審查的 SHA> main=<審查時的 main SHA>

刪除分支只在合併結果正確之後做：分支還停在合併的 head、已全部進 main、沒有別的開啟中 PR 用到它。刪不掉只警告。

回傳碼：0 可以合併或已正確合併；1 拒絕，沒有合併；2 讀取或合併失敗；3 已合併，但結果不是測試過的內容。

擋不住的情況：
- --lab-checks 只能證明 head 上有一個叫 lab-checks 的成功狀態；任何有寫入權限的人都能發這個狀態，程式分不出它是不是 lab_checks.py 發的。
- GitHub 的合併 API 能指定 PR 的 head，不能指定 main。重讀之後、合併之前的一兩秒內 main 若移動，還是會合併；
  合併後會比對，不同就回 3。流程規定只有一個人合併，所以平常不會發生。
- 所有審查都用同一個帳號，程式分不出結論是誰寫的。
- 直接用 gh pr merge 或網頁合併不會經過這支程式。
"""
import argparse
import json
import re
import subprocess
import sys
import time

OWNER, NAME = 'LJY-0702', 'BASTION'
REQUIRED_CHECKS = ('repository-policy', 'verify-pure')  # job names in .github/workflows/repository-checks.yml
WORKFLOW = 'repository-checks.yml'
LAB_CHECKS = 'lab-checks'  # commit status of tools/lab_checks.py; never one of the names above
# GitHub's own annotation when a job does not start because no Actions minutes are left or a payment failed.
NOT_STARTED = re.compile(r'The job was not started because .*(account payments|spending limit)')
MARK = 'BASTION-VERDICT'
VERDICT = re.compile(rf'{MARK}: (通過|需修改) head=([0-9a-f]{{40}}) main=([0-9a-f]{{40}})\r?')
# One request, so all facts are from the same moment.
QUERY = '''query($owner:String!,$name:String!,$number:Int!,$head:String!){repository(owner:$owner,name:$name){
ref(qualifiedName:"refs/heads/main"){target{oid} compare(headRef:$head){behindBy headTarget{oid}}}
pullRequest(number:$number){state isDraft baseRefName headRefName isCrossRepository headRefOid mergeable reviewDecision
mergeCommit{oid tree{oid} parents(first:3){nodes{oid}}}
reviews(last:100){totalCount nodes{state submittedAt lastEditedAt body commit{oid} comments(last:100){totalCount nodes{lastEditedAt}}}}
comments(last:100){totalCount nodes{createdAt lastEditedAt}}
commits(last:1){nodes{commit{oid tree{oid} statusCheckRollup{contexts(first:100){totalCount nodes{__typename
... on CheckRun{name status conclusion completedAt} ... on StatusContext{context state createdAt description}}}}}}}}}}'''

# For each branch, behindBy is the number of its commits that main does not have.
BRANCHES = '''query($owner:String!,$name:String!,$after:String){repository(owner:$owner,name:$name){id defaultBranchRef{name}
pullRequests(states:OPEN,first:100){totalCount nodes{number headRefName baseRefName}}
refs(refPrefix:"refs/heads/",first:100,after:$after){pageInfo{hasNextPage endCursor} nodes{name target{oid} compare(headRef:"refs/heads/main"){behindBy}}}}}'''
# GitHub deletes the branch only if it still points to $oid.
DELETE = '''mutation($repository:ID!,$ref:GitRefname!,$oid:GitObjectID!){updateRefs(input:{repositoryId:$repository,
refUpdates:[{name:$ref,beforeOid:$oid,afterOid:"0000000000000000000000000000000000000000"}]}){clientMutationId}}'''


class GitHubError(RuntimeError):
    pass


def gh(*args):
    done = subprocess.run(['gh', *args], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
    if done.returncode:
        raise GitHubError((done.stderr or done.stdout).strip())
    return done.stdout


def read(number, call=gh, wait=time.sleep):
    """Everything the decision needs. GitHub works out `mergeable` in the background, so UNKNOWN is asked again a few times."""
    for attempt in range(5):
        answer = json.loads(call('api', 'graphql', '-f', f'query={QUERY}', '-f', f'owner={OWNER}', '-f', f'name={NAME}',
                                 '-F', f'number={number}', '-f', f'head=refs/pull/{number}/head'))
        repository = answer['data']['repository']
        pr, main = repository['pullRequest'], repository['ref']
        if pr['mergeable'] != 'UNKNOWN' or pr['state'] != 'OPEN' or attempt == 4:
            return dict(pr=pr, main=main['target']['oid'], compare=main['compare'], head=pr['headRefOid'], commit=pr['commits']['nodes'][0]['commit'])
        wait(2)


def check_pr(s):
    pr = s['pr']; bad = []
    if pr['state'] != 'OPEN':
        bad.append(f'PR 不是開啟狀態（{pr["state"]}）。')
    if pr['isDraft']:
        bad.append('PR 還是草稿。')
    if pr['baseRefName'] != 'main':
        bad.append(f'PR 的目標分支是 {pr["baseRefName"]}，不是 main。')
    if pr['mergeable'] != 'MERGEABLE':
        bad.append(f'GitHub 沒有確認可以合併（{pr["mergeable"]}）：有衝突要先解決；UNKNOWN 就稍後再試。')
    if pr['reviewDecision'] == 'CHANGES_REQUESTED':
        bad.append('還有人在 GitHub 上要求修改（Request changes）。')
    if s['commit']['oid'] != s['head'] or s['compare']['headTarget']['oid'] != s['head']:
        bad.append('GitHub 的 head 資料前後不一致，可能剛推送過；稍後再試。')
    return bad


def check_main_current(s, verdict):
    """The check that was missing when #79 was merged: tests and review must be about the main of this moment."""
    bad = []
    if s['compare']['behindBy']:
        bad.append(f'head 沒有包含目前的 main（{s["main"][:7]}），少了 {s["compare"]["behindBy"]} 個 commit：CI 與審查都沒有測過合併後的內容。先併入最新的 main，再重跑 CI 與審查。')
    if verdict and verdict[2] != s['main']:
        bad.append(f'審查時的 main 是 {verdict[2][:7]}，目前是 {s["main"][:7]}：main 已經移動，要重新審查。')
    return bad


def contexts_of(s):
    return (s['commit']['statusCheckRollup'] or {}).get('contexts') or dict(totalCount=0, nodes=[])


def not_started(run, call):
    """The job ran no step and GitHub says why: billing. A job that ran can print the same words, so both are needed."""
    if run['conclusion'] != 'failure' or not run['output']['annotations_count']:
        return None
    notes = json.loads(call('api', f'repos/{OWNER}/{NAME}/check-runs/{run["id"]}/annotations'))
    note = next((n['message'] for n in notes if NOT_STARTED.match(n['message'] or '')), None)
    if note and not json.loads(call('api', f'repos/{OWNER}/{NAME}/actions/jobs/{run["id"]}'))['steps']:
        return note
    return None


def switched_off(head, call):
    """The workflow of the required checks is disabled by hand and never ran on this head."""
    api = f'repos/{OWNER}/{NAME}/actions/workflows/{WORKFLOW}'
    if json.loads(call('api', api))['state'] != 'disabled_manually':
        return False
    return json.loads(call('api', f'{api}/runs?head_sha={head}&per_page=1'))['total_count'] == 0


def lab_gate(s, call):
    """--lab-checks: (GitHub checks that the lab status stands in for, reasons to refuse, what is skipped).

    All attempts are read: the summary of a commit shows only the latest one, which could hide a real failure."""
    answer = json.loads(call('api', f'repos/{OWNER}/{NAME}/commits/{s["head"]}/check-runs?filter=all&per_page=100'))
    runs, bad, unstarted = answer['check_runs'], [], {}
    if answer['total_count'] != len(runs):
        return {}, ['GitHub 檢查的執行次數太多，沒有全部讀到。'], []
    off = switched_off(s['head'], call)
    for name in REQUIRED_CHECKS:
        real, notes = [], []
        for run in (r for r in runs if r['name'] == name and r['conclusion'] not in ('success', 'skipped')):
            note = not_started(run, call)
            notes.append(note) if note else real.append(run['conclusion'] or run['status'])
        if real:
            bad.append(f'檢查 {name} 真的跑過而且沒有成功（{"、".join(real)}），lab-checks 不能代替。')
        elif notes:
            unstarted[name] = f'沒有啟動：{notes[0]}'
        elif off and not any(r['name'] == name for r in runs):
            unstarted[name] = f'{WORKFLOW} 已手動停用，這個 head 沒有任何執行'
    if not unstarted:
        return {}, bad, ['--lab-checks：沒有略過任何 GitHub 檢查。']
    status = next((n for n in contexts_of(s)['nodes'] if n.get('context') == LAB_CHECKS), None)
    if not status or status['state'] != 'SUCCESS':
        return {}, bad + [f'head {s["head"][:7]} 沒有成功的 {LAB_CHECKS}，不能代替沒有啟動的檢查。'], []
    skipped = [f'--lab-checks：略過 GitHub 檢查 {name}（{why}）' for name, why in unstarted.items()]
    skipped.append(f'--lab-checks：改用 {LAB_CHECKS}（{status.get("description")}，{status["createdAt"]}）')
    return unstarted, bad, skipped


def check_ci(s, excused=()):
    contexts = contexts_of(s); bad = []
    found = [(n.get('name') or n.get('context'), n.get('conclusion') or n.get('status') or n.get('state'), n['__typename'] == 'CheckRun') for n in contexts['nodes']]
    # A required job skipped on a draft stays listed beside the run that came later; that other run decides.
    # Only a check run counts as that: anyone with write access can post a commit status with the same name.
    ran = {n for n, r, is_run in found if is_run and r != 'SKIPPED'}
    # `excused`: every failed run of these was a job that never started, so it says nothing about the code.
    results = [(n, r) for n, r, is_run in found if not (is_run and ((r == 'SKIPPED' and n in REQUIRED_CHECKS and n in ran) or (r == 'FAILURE' and n in excused)))]
    for name in REQUIRED_CHECKS:
        if name not in excused and name not in [n for n, _ in results]:
            bad.append(f'head {s["head"][:7]} 沒有必要的檢查 {name}。')
    for name, result in results:
        if result != 'SUCCESS' and (name in REQUIRED_CHECKS or result not in ('SKIPPED', 'NEUTRAL')):
            bad.append(f'檢查 {name} 沒有成功（{result}）。')
    if contexts['totalCount'] != len(contexts['nodes']):
        bad.append('檢查太多，沒有全部讀到。')
    return bad


def latest_verdict(s):
    """(verdict, reasons). Only the very last review counts, and anything written or edited after it makes it void."""
    reviews = s['pr']['reviews']['nodes']
    if any(r['submittedAt'] is None for r in reviews):
        return None, ['有一則還沒送出的審查；送出或捨棄後再試。']
    if not reviews:
        return None, ['沒有任何審查。']
    review = max(enumerate(reviews), key=lambda x: (x[1]['submittedAt'], x[0]))[1]
    found = VERDICT.fullmatch(review['body'].split('\n')[0])  # the first line only: whatever opens a quote or an example comes before it
    if not found or review['body'].count(MARK) != 1:
        return None, [f'最新的審查（{review["submittedAt"]}）第一行不是 {MARK}，或格式不對，或這個標記出現不只一次；較早的結論不算數。']
    verdict = found.groups(); bad = []
    if verdict[0] != '通過':
        bad.append('最新的審查結論是「需修改」。')
    if review['state'] not in ('COMMENTED', 'APPROVED'):
        bad.append(f'最新的審查狀態是 {review["state"]}，不能當成通過。')
    written = [s['pr']['reviews'], s['pr']['comments'], *(r['comments'] for r in reviews)]
    if any(w['totalCount'] != len(w['nodes']) for w in written):
        bad.append('審查或留言超過 100 則，沒有全部讀到，不能確認結論沒有被撤回；改開新的 PR。')
    if any((n['lastEditedAt'] or '') >= review['submittedAt'] for w in written for n in w['nodes']):
        bad.append('有審查或留言在結論之後被改過；請審查者看過後重新送一則結論。')
    if any(c['createdAt'] >= review['submittedAt'] for c in s['pr']['comments']['nodes']):
        bad.append('結論之後有新留言，可能撤回結論；請審查者看過後重新送一則結論。')
    if verdict[1] != s['head'] or (review['commit'] or {}).get('oid') != s['head']:
        bad.append(f'審查的 SHA 是 {verdict[1][:7]}，目前的 head 是 {s["head"][:7]}：審查之後又有新的 commit。')
    contexts = ((s['commit']['statusCheckRollup'] or {}).get('contexts') or {}).get('nodes', [])
    if any((n.get('completedAt') or n.get('createdAt') or '9') > review['submittedAt'] for n in contexts):
        bad.append('審查結論比 CI 結果早：CI 在審查之後才跑完或重跑過，要依新的結果重新審查。')
    return verdict, bad


def refusals(s, excused=()):
    verdict, bad = latest_verdict(s)
    return check_pr(s) + check_main_current(s, verdict) + check_ci(s, excused) + bad


def after_merge(tested, now):
    """The merge commit must join exactly the tested main and head, and hold the tested files."""
    merged = now['pr']['mergeCommit']; bad = []
    if [p['oid'] for p in merged['parents']['nodes']] != [tested['main'], tested['head']]:
        bad.append('merge commit 的上一層不是測試過的 main 與 head：合併的瞬間 main 移動了。')
    if merged['tree']['oid'] != tested['commit']['tree']['oid']:
        bad.append('合併後的檔案和測試過的 head 不同。')
    return bad


def branches(call=gh):
    """(repository id, {branch: (tip, why it must stay, or None)})."""
    found, after = {}, []
    while True:
        r = json.loads(call('api', 'graphql', '-f', f'query={BRANCHES}', '-f', f'owner={OWNER}', '-f', f'name={NAME}', *after))['data']['repository']
        prs = r['pullRequests']
        if prs['totalCount'] != len(prs['nodes']):
            raise GitHubError('開啟中的 PR 太多，沒有全部讀到')
        for ref in r['refs']['nodes']:
            name = ref['name']; users = [p['number'] for p in prs['nodes'] if name in (p['headRefName'], p['baseRefName'])]; why = None
            if name in ('main', r['defaultBranchRef']['name']):
                why = '是 main 或預設分支'
            elif users:
                why = '開啟中的 PR 還在用：' + '、'.join(f'#{n}' for n in users)
            elif ref['compare']['behindBy']:
                why = f'有 {ref["compare"]["behindBy"]} 個 commit 不在 main'
            found[name] = (ref['target']['oid'], why)
        if not r['refs']['pageInfo']['hasNextPage']:
            return r['id'], found
        after = ['-f', f'after={r["refs"]["pageInfo"]["endCursor"]}']


def delete_branch(tested, call=gh):
    """Only a warning when it fails: the merge itself is done and correct."""
    name = tested['pr']['headRefName']
    try:
        if tested['pr']['isCrossRepository']:
            print(f'警告：分支 {name} 在別的 repo，沒有刪除。')
            return
        repository, found = branches(call)
        if name not in found:
            print(f'遠端分支 {name} 已經不在了。')
            return
        tip, why = found[name]
        if tip != tested['head']:
            why = f'合併後又移動到 {tip[:7]}'
        if why:
            print(f'警告：遠端分支 {name} 沒有刪除：{why}。')
            return
        call('api', 'graphql', '-f', f'query={DELETE}', '-f', f'repository={repository}', '-f', f'ref=refs/heads/{name}', '-f', f'oid={tip}')
        print(f'已刪除遠端分支 {name}（{tip}）。')
    except (GitHubError, subprocess.TimeoutExpired, OSError, ValueError, KeyError, TypeError) as error:
        print(f'警告：遠端分支 {name} 沒有刪除：{error}')


def leftover_branches(call=gh):
    left = [(name, tip) for name, (tip, why) in sorted(branches(call)[1].items()) if why is None]
    for name, tip in left:
        print(f'{tip}  {name}')
    print(f'{len(left)} 個遠端分支已全部進 main，而且沒有開啟中的 PR。只列出，沒有刪除。')
    return 0


def run(number, merge=False, call=gh, wait=time.sleep, lab=False):
    def verdict_of(s):
        excused, extra, skipped = lab_gate(s, call) if lab else ((), [], [])
        bad = extra + refusals(s, excused)
        print(f'PR #{number}  head {s["head"]}  main {s["main"]}')
        for line in skipped:
            print(f'  {line}')
        for reason in bad:
            print(f'  拒絕：{reason}')
        return bad

    first = read(number, call, wait)
    if verdict_of(first):
        return 1
    if not merge:
        print('檢查通過，沒有合併。要合併就加 --merge。')
        return 0
    print('合併前重讀一次。')
    tested = read(number, call, wait)
    if verdict_of(tested):
        return 1
    failure = None
    try:
        call('pr', 'merge', str(number), '--repo', f'{OWNER}/{NAME}', '--merge', '--match-head-commit', tested['head'])
    except (GitHubError, subprocess.TimeoutExpired) as error:
        failure = error  # it may still have merged, for example when the answer got lost
    for attempt in range(5):
        now = read(number, call, wait)
        if now['pr']['state'] == 'MERGED' and now['pr']['mergeCommit']:
            break
        if failure:
            print(f'合併失敗，PR 沒有合併：{failure}')
            return 2
        wait(2)
    else:
        print('GitHub 還沒回報合併結果。先不要合併別的 PR，到 GitHub 上確認。')
        return 2
    if failure:
        print(f'PR 已合併，但 gh 回報錯誤：{failure}')
    bad = after_merge(tested, now)
    if bad:
        print(f'已合併成 {now["pr"]["mergeCommit"]["oid"]}，但這不是測試過的內容：')
        for reason in bad:
            print(f'  {reason}')
        print('停止合併其他 PR，看 main 的 CI；失敗就先開 PR 修 main。')
        return 3
    print(f'已合併成 {now["pr"]["mergeCommit"]["oid"]}，內容和測試過的 head 相同。')
    delete_branch(tested, call)
    return 0


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding='utf-8', errors='replace')
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('number', type=int, nargs='?', help='PR 編號')
    p.add_argument('--merge', action='store_true', help='檢查全部成立時真的合併')
    p.add_argument('--lab-checks', action='store_true', help='GitHub 因帳務沒有啟動檢查時，接受 head 上成功的 lab-checks 狀態（06 第 3 節）')
    p.add_argument('--leftover-branches', action='store_true', help='只列出可以清掉的遠端分支，不刪除')
    a = p.parse_args()
    if (a.number is None) != a.leftover_branches or ((a.merge or a.lab_checks) and a.leftover_branches):
        p.error('給一個 PR 編號，或只給 --leftover-branches')
    try:
        if a.leftover_branches:
            return leftover_branches()
        return run(a.number, a.merge, lab=a.lab_checks)
    except (GitHubError, subprocess.TimeoutExpired, OSError, ValueError, KeyError, TypeError, IndexError) as error:
        print(f'讀不到或讀不懂 GitHub 的資料，當成不能合併：{type(error).__name__}: {error}')
        return 2


if __name__ == '__main__':
    sys.exit(main())
