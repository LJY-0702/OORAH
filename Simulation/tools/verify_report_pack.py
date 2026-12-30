"""Checks of make_report_pack.py on the small synthetic world of verify_image_chain.py: images of the chain made again, choice by rule, honest failures.

numpy and Pillow only, no Unreal, no git-ignored files, under a minute. The clip is checked only where the pinned ffmpeg is installed (Windows).
"""
import argparse
import csv
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import make_report_pack as pack, report_pack_drawing as drawing, run_image_chain as chain, score_od  # noqa: E402
from tools.verify_image_chain import SECONDS, make_world  # noqa: E402
from tools.verify_od_chain import call  # noqa: E402

FAILED = []


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


def refused(name, word, *args, output):
    code, text = call(pack.main, *args, '--output', output); text += f' {code}'
    check(name, code not in (0, None) and word in text and not (output / 'index.md').exists(), text.strip()[-140:])


def pack_is_complete(folder):
    """Every file is in the index and every link of the index is a file."""
    text = (folder / 'index.md').read_text(encoding='utf-8'); linked = set(re.findall(r'\]\(([^)]+)\)', text)); here = {p.name for p in folder.iterdir()}
    check('index_links_exist', linked <= here, str(linked - here)); check('index_names_every_file', all(x in text for x in here - {'index.md', 'pack.json'}), str([x for x in here if x not in text]))
    check('index_says_what_may_not_be_claimed', all(x in text for x in ('## 不可以這樣說', '模擬', '開發世界', 'make_report_pack.py', '抽籤的種子', 'commit')))
    return text


def against_the_chain(a, run):
    """Found targets and false alarms worked out here from the stored spots equal what the chain counted while it made the images."""
    r = pack.Result(a)
    with np.load(run / 'truth-images.npz') as z:
        rows, images, k = z['truth'], z['images'], z['noises'].tolist().index('noisy')
    hit = {(int(x[0]), int(x[1]), int(x[2])) for x in rows if x[8 + 4 * k]}; mine = {(int(o), int(f), int(i)) for o, f, i, h in zip(r.o, r.f, r.i, r.hit) if h}
    check('found_targets_as_the_chain_counted', len(mine) > 100 and mine <= hit and len(hit - mine) <= 0.01 * len(hit), f'{len(mine)} here, {len(hit)} in the chain')
    check('false_alarms_as_the_chain_counted', abs(len(r.false) - images[:, 3 + k].sum()) <= 2, f'{len(r.false)} here, {images[:, 3 + k].sum()} in the chain')
    return r


def main(cache):
    if not drawing.has_chinese_font():
        print('no Chinese font here: the labels are not readable in this test'); drawing.has_chinese_font = lambda: True
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); world, run = tmp / 'world', tmp / 'run'; make_world(world); files = ['--world', world, '--stars', world / 'stars.npz']
        made = ['--output', run, '--every', 5, '--target-free', 4, 10, '--to-hour', SECONDS / 3600, '--noise', 'noisy', '--workers', 2]
        strict = json.loads(score_od.DEFAULT_CONFIG.read_text(encoding='utf-8')); strict['limits']['pos_err_m'] = 1e-9; (tmp / 'strict.json').write_text(json.dumps(strict), encoding='utf-8')
        for extra in ([], ['--config', tmp / 'strict.json', '--result', 'strict']):
            code, text = call(chain.main, *files, *made, *extra)
            if code:
                check('chain_runs', False, text[-800:]); return
        first = tmp / 'pack'; code, text = call(pack.main, *files, '--chain', run, '--output', first, '--no-clip'); check('pack_is_made', code == 0, text[-300:])
        if code:
            return
        text = pack_is_complete(first); record = json.loads((first / 'pack.json').read_text(encoding='utf-8')); names = {x['name'] for x in record['images']}
        check('every_case_that_exists_is_shown', names == {k for k, n in record['cases'].items() if n} and {'bright', 'faint', 'false-alarm', 'empty'} <= names, str(record['cases']))
        check('images_made_again_give_the_stored_spots', record['checked_images'] == len(record['images']) and record['largest_difference_rad'] <= pack.SAME_SPOT_RAD, f'{record["checked_images"]} images')
        with np.load(first / 'raw-images.npz') as z:
            raw = {k: z[k] for k in z.files}
        check('raw_pixels_of_every_image', len(raw) == len(names) and all(x.dtype == np.uint16 and x.shape == (240, 320) and x.std() > 0 for x in raw.values()))
        for x in record['images']:
            Image.open(first / x['file']).verify()
        with (first / 'objects.csv').open(encoding='utf-8-sig') as f:
            check('one_row_for_each_object', len(list(csv.reader(f))) == 1 + json.loads((run / 'noisy/od/score.json').read_text(encoding='utf-8'))['eligible'])

        again = tmp / 'again'; call(pack.main, *files, '--chain', run, '--output', again, '--no-clip'); other = tmp / 'other'; call(pack.main, *files, '--chain', run, '--output', other, '--no-clip', '--seed', 1); images = lambda p: json.loads((p / 'pack.json').read_text(encoding='utf-8'))['images']  # noqa: E731
        check('same_seed_same_pictures', images(first) == images(again) and all((first / x['file']).read_bytes() == (again / x['file']).read_bytes() for x in images(first))); check('another_seed_chooses_others', images(first) != images(other))

        bad = tmp / 'bad'; code, text = call(pack.main, *files, '--chain', run, '--output', bad, '--no-clip', '--result', 'strict', '--noise', 'noisy'); shown = {x['name'] for x in images(bad)} if code == 0 else set(); index = (bad / 'index.md').read_text(encoding='utf-8') if code == 0 else ''
        check('failed_orbits_are_shown', 'failed-orbit' in shown and '**否**' in index, text[-200:] if code else '')
        normal = (first / 'index.md').read_text(encoding='utf-8')
        check('other_thresholds_are_not_called_those_of_07', '不是 07 規格的' in index and '07 規格第 3 節的門檻' not in index and '07 規格第 3 節的門檻' in normal and '不是 07 規格的' not in normal)
        check('says_what_may_not_be_claimed', all(x in normal for x in pack.NOT_SHOWN))

        # charts from score.json alone: no world is opened
        one = json.loads((run / 'noisy/od/score.json').read_text(encoding='utf-8')); scores = []
        for seed in (101, 102, 103, 301):       # a score of its own for each world
            (tmp / f'score-{seed}.json').write_text(json.dumps(dict(one, provenance=dict(one['provenance'], seed=seed))), encoding='utf-8'); scores.append(f'{seed}={tmp / f"score-{seed}.json"}')
        show, scores = scores[3], scores[:3]; page = tmp / 'scores.html'
        code, text = call(pack.main, '--from-scores', *scores, '--noise', 'noisy', '--source', 'test', '--output', page); written = page.read_text(encoding='utf-8') if code == 0 else ''
        check('page_from_scores_alone', code == 0 and written.count('data:image/png;base64,') == 2 and '世界 103' in written and all(x in written for x in pack.NOT_SHOWN) and f'世界 101 {one["pairs"]["eligible"]["missed"]}/{one["pairs"]["eligible"]["total"]} 對' in written, text[-300:] if code else '')
        refused('scores_with_other_thresholds_do_not_mix', 'different thresholds', '--from-scores', scores[0], f'102={run / "noisy/strict/score.json"}', '--noise', 'noisy', '--source', 'test', output=tmp / 'x5.html')
        for name, given, noise, title in (('three_unseen_worlds_clean_are_the_acceptance', scores, 'clean', '驗收成績'), ('one_world_is_not_the_acceptance', scores[:1], 'clean', '成績和門檻'),
                                          ('a_show_world_is_not_the_acceptance', [*scores[:2], show], 'clean', '成績和門檻'), ('noisy_images_are_not_the_acceptance', scores, 'noisy', '成績和門檻')):
            out = tmp / f'{name}.html'; code, text = call(pack.main, '--from-scores', *given, '--noise', noise, '--source', 'test', '--output', out)
            check(name, code == 0 and f'<h2>{title}</h2>' in out.read_text(encoding='utf-8'), text[-300:] if code else '')
        refused('refuses_the_same_score_twice', 'same score', '--from-scores', scores[0], scores[1], f'103={tmp / "score-101.json"}', '--noise', 'clean', '--source', 'test', output=tmp / 'x6.html')
        refused('refuses_the_same_world_twice', 'same world', '--from-scores', scores[0], f'101={tmp / "score-102.json"}', '--noise', 'clean', '--source', 'test', output=tmp / 'x7.html')

        a = type('A', (), dict(world=world, chain=run, noise='noisy', result='od', score=None, release=None)); r = against_the_chain(a, run)
        lost = r.counts & ~r.hit; check('missed_targets_are_shown_when_there_are_any', ('missed' in names) == bool(lost.any()), f'{int(lost.sum())} missed')

        # pictures of another run, another world or a sealed one
        def changed(name, edit):
            folder = tmp / name; shutil.copytree(run, folder); path = folder / 'chain.json'; x = json.loads(path.read_text(encoding='utf-8')); edit(x['settings']); path.write_text(json.dumps(x), encoding='utf-8'); return folder
        refused('refuses_images_that_differ', 'made again', *files, '--chain', changed('noise', lambda s: s['sensors']['noisy'].update(noise_seed=5)), '--no-clip', output=tmp / 'x1')
        refused('refuses_other_stars', 'star cache', *files, '--chain', changed('stars', lambda s: s.update(stars_sha256='0')), '--no-clip', output=tmp / 'x2')
        moved = tmp / 'moved'; shutil.copytree(world, moved); (moved / 'scenario.json').write_text((world / 'scenario.json').read_text(encoding='utf-8') + ' ', encoding='utf-8')
        refused('refuses_another_world', 'scenario.json', '--world', moved, '--stars', world / 'stars.npz', '--chain', run, '--no-clip', output=tmp / 'x3')
        sealed = tmp / 'sealed'; sealed.mkdir(); (sealed / 'scenario.json').write_text('{"seed": 101}', encoding='utf-8')      # nothing else is there: it must stop before looking
        refused('sealed_seeds_need_their_release', '101', '--world', sealed, '--stars', world / 'stars.npz', '--chain', run, '--no-clip', output=tmp / 'x4')
        refused('refuses_an_existing_folder', 'exists', *files, '--chain', run, '--no-clip', output=run)

        ffmpeg = pack.find_ffmpeg(cache)
        if ffmpeg.is_file():
            pack.CLIP_LEAST_S = 1.0; pack.BRIGHT_MAG = 9.0; code, text = call(pack.main, *files, '--chain', run, '--output', tmp / 'clip', '--setup-cache', cache); clip = json.loads((tmp / 'clip/pack.json').read_text(encoding='utf-8'))['clip'] if code == 0 else None
            check('clip_is_made', bool(clip) and (tmp / 'clip/pass.mp4').stat().st_size > 1000 and clip['images'] <= pack.CLIP_IMAGES, text[-200:] if code else str(clip))
        else:
            print(f'SKIP clip: no {ffmpeg}')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); ap.add_argument('--setup-cache', type=Path, default=ROOT / '.setup-cache', help='a git worktree has none: give that of the main folder')
    main(ap.parse_args().setup_cache); print('FAILED: ' + ', '.join(FAILED) if FAILED else 'report pack: all checks passed'); raise SystemExit(bool(FAILED))
