"""The whole small chain on a synthetic world: images -> M1 ... M5 -> stage page, with one command, and the rehearsal of the stage.

numpy and Pillow only, no GMAT, no Unreal, no git-ignored files, about a minute. On a designed world: tools/run_small_chain.py.
"""
import json
from pathlib import Path
import shutil
import sys
import tempfile
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from od import detections, m2  # noqa: E402
from od.data import Measurements  # noqa: E402
from stage.world import IdealWorld, ImageWorld  # noqa: E402
from tools import rehearse_stage, run_small_chain  # noqa: E402
from tools.verify_image_chain import make_world  # noqa: E402
from tools.verify_od_chain import call  # noqa: E402

FAILED = []


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def small_world(tmp):
    """Same conditions as the tracked spec with fewer objects, built once, and an unfinished world is not used."""
    spec, tracked = run_small_chain.small_spec(), read(run_small_chain.SPEC)
    differ = {k for k in tracked if spec[k] != tracked[k]} | {k for k in tracked['conditions'] if spec['conditions'][k] != tracked['conditions'][k]}
    check('small_world_keeps_every_condition_but_the_count', differ == {'selection', 'conditions', 'eligible_count'}, str(sorted(differ)))
    asked = []
    with mock.patch.object(run_small_chain, 'tool', lambda name, *args: asked.append((name, *map(str, args)))):
        run_small_chain.world_folder(tmp / 'new', tmp / 'cache')
        (tmp / 'half').mkdir()
        try:
            run_small_chain.world_folder(tmp / 'half', tmp / 'cache'); refused = False
        except ValueError:
            refused = True
    check('a_missing_world_is_built_from_seed_1', len(asked) == 1 and asked[0][0] == 'build_designed_world.py' and asked[0][asked[0].index('--seed') + 1] == '1', str(asked))
    check('an_unfinished_world_is_refused', refused)


def drawn_from_the_images(world, spots, tmp):
    """The camera view shows what M1 and M2 found: it stays right when the simulated positions are gone."""
    blind = tmp / 'blind'; shutil.copytree(world, blind); path = blind / 'measurements/ideal/l1-0000.npz'
    with np.load(path) as z:
        true = dict(z)
    np.savez(path, **dict(true, **{k: np.zeros_like(true[k]) for k in ('u_px', 'v_px', 'ra_rad', 'dec_rad')}))
    stage, ideal = ImageWorld(blind, spots), IdealWorld(world, 0, 0, *(s / 3600 for s in detections.read(spots)[1]['window_s']))
    shown = ideal.busiest(); asked = []
    with mock.patch.object(m2, 'link', lambda z, *a, link=m2.link, **kw: asked.append(set(z.observer.tolist())) or link(z, *a, **kw)):
        stage.busiest(); view = stage.view(shown, [shown])
    check('the_page_runs_m2_for_a_few_cameras_only', 0 < len(set().union(*asked)) <= 4 < stage.n_observers, str(asked))     # for all of them a full world takes over a minute
    points = np.array([p for s in view['spots'] for p in s]).reshape(-1, 6)
    own = true['observer'] == shown; t = true['frame'][own] / ideal.rates[shown]      # this world has one pass for each camera
    off = np.hypot(*(np.interp(points[:, 0], t, true[k][own]) - points[:, c] for k, c in (('u_px', 1), ('v_px', 2))))
    check('the_page_draws_what_m1_found', len(points) > 10 and off.max() < 1, f'{len(points)} points, farthest {off.max(initial=0):.2f} px from the true path')
    z, meta = detections.read(spots); keep = z.observer != ideal.busiest(); detections.write(tmp / 'missed.npz', Measurements(*(getattr(z, k)[keep] for k in ('t', 'observer', 'u', 'sigma'))), meta)
    fewer = ImageWorld(world, tmp / 'missed.npz'); chosen = fewer.busiest()
    check('the_shown_camera_is_chosen_by_what_m1_found', chosen != ideal.busiest() and len(fewer.view(chosen, [chosen])['spots']) > 0, f'camera {chosen}; the simulator would choose {ideal.busiest()}')
    check('the_page_says_what_it_draws', 'M1' in stage.notes['boxNote'] and '不是演算法偵測結果' in ideal.notes['boxNote'] and '不是演算法' not in ''.join(stage.notes.values()), str(stage.notes))


def judged(run):
    """The score without its measured errors: the phone and the laptop may use other programs for M2 and M3, which differ in the last digits."""
    s = run['score']
    return {k: s[k] for k in ('eligible', 'found', 'not_found', 'pair_precision', 'pairs', 'orbit_pass', 'parameter_pass')} | dict(objects=sorted((o['instance_id'], o['tracklets'], o['failed']) for o in s['objects']))


def main():
    with tempfile.TemporaryDirectory(prefix='verify_small_chain_', ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp); small_world(tmp)
        world, images = tmp / 'world', tmp / 'images'; make_world(world)
        command = ['--world', world, '--images', images, '--stars', world / 'stars.npz', '--every', 5, '--', '--port', 0, '--output-root', tmp / 'stage', '--exit-when-done']
        code, text = call(run_small_chain.main, *command)
        runs = sorted((tmp / 'stage').glob('*')); check('one_command_reaches_the_page', code == 0 and len(runs) == 1, '' if code == 0 else text[-1500:])
        if code or not runs:
            return
        score, record = read(runs[0] / 'result/score.json'), read(runs[0] / 'stage.json')
        check('every_object_found_from_images', score['found'] == score['eligible'] == 2 and score['pair_precision'] == 1.0, f'{score["found"]}/{score["eligible"]}')
        source = read(runs[0] / 'result/catalogue.json')['provenance']['settings'].get('source')
        check('the_catalogue_comes_from_images', source == 'images' and 'M1' in record['input'], record['input'])
        spots = images / 'noisy/detections.npz'; drawn_from_the_images(world, spots, tmp)

        out = tmp / 'rehearsal'
        code, text = call(rehearse_stage.main, '--world', world, '--detections', spots, '--runs', 2, '--lost-run', 2, '--port', 0, '--output', out)
        if not (out / 'rehearsal.json').is_file():
            check('rehearsal_is_recorded', False, text[-1500:]); return
        x = read(out / 'rehearsal.json'); first, second = x['runs']
        check('rehearsal_passes_with_the_phone_lost_once', code == 0 and x['passed'] and [r['share_from'] for r in x['runs']] == ['phone', 'standby'] and bool(second['lost']), text[-800:])
        check('rehearsal_keeps_times_and_numbers', all(r['total_s'] > 0 and r['wall_s'] and r['engines']['laptop']['engine'] in ('cpp', 'python') and r['score']['found'] == 2 and r['score']['error_median'] for r in x['runs']))
        check('losing_the_phone_changes_no_result', judged(first) == judged(second) and second['compared_with_first']['only_here'] == second['compared_with_first']['only_there'] == 0 and second['compared_with_first']['position_m'] < 1e-3, str(second['compared_with_first']))
        broken = rehearse_stage.problems(dict(first, share_from='standby'), lost=False), rehearse_stage.problems(dict(second, share_from='phone'), lost=True), rehearse_stage.problems(dict(first, score=None), lost=False)
        check('a_bad_run_is_not_passed', all(broken) and not rehearse_stage.problems(first, lost=False), str(broken))


if __name__ == '__main__':
    main()
    print(f'{"FAILED: " + ", ".join(FAILED) if FAILED else "ALL PASSED"}')
    raise SystemExit(bool(FAILED))
