"""One world on the graphics card, from images to scores, against a finished CPU run of the same world (#49). Scorer side: reads scores.

    python -B Simulation/tools/compare_gpu_world.py --world <designed world> --cpu <finished run_image_chain.py output> --stars <stars .npz> --output <new folder>

Plan, noise and settings are those of the CPU run (its chain.json). Writes <output>/run/ (run_image_chain.py --gpu), <output>/compare.md and
compare.json. Started again it continues. The CPU run is only read, and must be complete: nothing is compared with half a result.
Without noise the spots must be the same (limits of verify_m1_native.py) and so must the objects and their orbits (limits of verify_od_native.py).
With noise the card draws other random numbers: then only counts and scores stand side by side, and tools/compare_image_runs.py compares the statistics.
Exit code 0: the comparison is complete, whatever it says; `same` in compare.json is the answer. 1: something could not be run or read.
"""
import argparse
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from adapter.provenance import git_state  # noqa: E402
from od import data, detections  # noqa: E402
from tools import run_image_chain  # noqa: E402
from tools.acceptance_table import markdown  # noqa: E402

DIRECTION, SIGMA = 1e-9, 1e-6       # rad, relative: verify_m1_native.py
ORBIT = 0.01                        # position and velocity: of the standard deviation (verify_od_native.py); variances: relative
CHI2 = 0.01                         # verify_od_native.py
SCHEMA = 'bastion.gpu-compare/1'


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def arguments(a, settings, noise):
    """run_image_chain.py with the plan and the settings of the CPU run."""
    p, removal = settings['frame_plan'], settings['star_removal']
    out = ['--world', a.world, '--output', a.output / 'run', '--stars', a.stars, '--gpu', '--workers', a.workers, '--noise', noise, '--every', p['every'], '--coverage', p['coverage'], '--pad', p['pad'],
           '--target-free', *p['target_free'], '--plan-seed', p['plan_seed'], '--from-hour', p['window_s'][0] / 3600, '--to-hour', p['window_s'][1] / 3600, '--block', settings['block'], '--star-removal', removal['method'], '--catalogue-error', *removal['catalogue_error']]
    for name in ('observers', 'objects'):
        if p.get(name):
            out += [f'--{name}', *p[name]]
    return [str(x) for x in out + (['--release', a.release] if a.release else [])]


def same_settings(cpu, card):
    """What decides the light, the detector and M1 must be equal; programs and the kind of computer differ by design."""
    return sorted(k for k in set(cpu) | set(card) if k not in ('sources', 'images_made_on') and cpu.get(k) != card.get(k))


def spots(cpu, card):
    """The spots given to M2, image by image; the order inside an image does not count."""
    a, b = (detections.read(p)[0] for p in (cpu, card)); out = dict(cpu=len(a.t), card=len(b.t))
    a, b = ((z, np.lexsort((z.u[:, 2].round(7), z.u[:, 1].round(7), z.u[:, 0].round(7), z.t, z.observer))) for z in (a, b))
    if out['cpu'] != out['card']:
        return dict(out, same=False)
    (a, i), (b, j) = a, b; gap = np.linalg.norm(a.u[i] - b.u[j], axis=1)
    if len(gap) and gap.max() >= DIRECTION:       # a rounded direction can sort two spots of one image differently: look for the closest
        i, j = (np.lexsort((z.t, z.observer)) for z in (a, b)); order = []
        if not (np.array_equal(a.t[i], b.t[j]) and np.array_equal(a.observer[i], b.observer[j])):
            return dict(out, same=False)
        cuts = np.flatnonzero(np.r_[True, (np.diff(a.t[i]) != 0) | (np.diff(a.observer[i]) != 0), True])
        for x, y in zip(cuts, cuts[1:]):
            order.append(j[x:y][np.linalg.norm(a.u[i[x:y]][:, None] - b.u[j[x:y]][None], axis=2).argmin(1)])
        j = np.concatenate(order)
        if len(np.unique(j)) != len(j):
            return dict(out, same=False)
        gap = np.linalg.norm(a.u[i] - b.u[j], axis=1)
    moments = np.array_equal(a.t[i], b.t[j]) and np.array_equal(a.observer[i], b.observer[j]); sigma = np.abs(b.sigma[j] / a.sigma[i] - 1)
    out.update(largest_direction_rad=float(gap.max(initial=0)), largest_sigma_relative=float(sigma.max(initial=0)))
    return dict(out, same=bool(moments and out['largest_direction_rad'] < DIRECTION and out['largest_sigma_relative'] < SIGMA))


def apart(x, y):
    """How far two orbits of the same tracklets are apart: position (m), velocity (m/s), both in standard deviations, covariance (relative), chi2. Anything
    that is not a finite number, or that only one of them has, counts as infinitely far."""
    if x['state'] is None and y['state'] is None:
        return np.zeros(6)
    if x['state'] is None or y['state'] is None or bool(x['hyperbolic']) != bool(y['hyperbolic']) or x['dof'] != y['dof'] or (x['chi2'] is None) != (y['chi2'] is None):
        return np.full(6, np.inf)
    d = np.subtract(x['state'], y['state']); one, two = (np.diag(data.unpack_cov(z['cov_upper'])) for z in (x, y)); r, v = np.linalg.norm(d[:3]), np.linalg.norm(d[3:])
    with np.errstate(all='ignore'):
        out = np.array([r, v, r / np.sqrt(one[:3].sum()), v / np.sqrt(one[3:].sum()), np.abs(two / one - 1).max(), abs((x['chi2'] or 0) - (y['chi2'] or 0))])
    return np.where(np.isfinite(out), out, np.inf)


def orbits(cpu, card):
    """Every orbit, also those of a single tracklet. Objects are sets of tracklets: the order in which M4 joined them is not a result."""
    (a, _, _), (b, _, _) = (data.read_tracks(p / 'tracks.bin') for p in (cpu, card)); every = [data.read_catalogue(p / 'catalogue.json')['orbits'] for p in (cpu, card)]; one, two = ({frozenset(o['tracklets']): o for o in x} for x in every)
    near = lambda x, y, name, limit: getattr(x, name).shape == getattr(y, name).shape and bool((np.abs(getattr(x, name) - getattr(y, name)) < limit).all())  # noqa: E731   NaN is never near
    tracks = len(a) == len(b) and all((x.observer, x.satellite, x.n_detections) == (y.observer, y.satellite, y.n_detections) and near(x, y, 't', 1e-9) and near(x, y, 'u', DIRECTION) and near(x, y, 'sigma', SIGMA * x.sigma.min()) and near(x, y, 'pos', 1e-4) and near(x, y, 'vel', 1e-7) for x, y in zip(a, b))
    out = dict(tracklets=[len(a), len(b)], same_tracklets=bool(tracks), objects=[len(x) for x in every], from_two_or_more=[sum(len(o['tracklets']) >= 2 for o in x) for x in every])
    if not tracks:      # numbers of tracklets mean nothing between two different lists
        return dict(out, same=False)
    out['only_one_has'] = len(one.keys() ^ two.keys()); same = one.keys() == two.keys() and len(every[0]) == len(one) and len(every[1]) == len(two)
    for name, keys in (('joined', [k for k in one if len(k) >= 2 and k in two]), ('single', [k for k in one if len(k) == 1 and k in two])):
        d = np.array([apart(one[k], two[k]) for k in keys]).reshape(-1, 6); fine = (d[:, 2:] < [ORBIT, ORBIT, ORBIT, CHI2]).all(1); same &= bool(fine.all())
        worst = [float(x) if np.isfinite(x) else 'not comparable' for x in d.max(axis=0, initial=0)]; out[name] = dict(compared=len(keys), different=[sorted(k) for k, ok in zip(keys, fine) if not ok], **dict(zip(('position_m', 'velocity_m_s', 'position_sigma', 'velocity_sigma', 'covariance_relative', 'chi2'), worst)))
    return dict(out, same=bool(same))


def scores(path):
    """The rows of 07 section 3, as in acceptance_table.py."""
    x = read(path); keep = {k: x[k] for k in ('eligible', 'found', 'found_rate', 'pair_precision', 'orbit_pass', 'parameter_pass', 'targets_met', 'targets', 'limits')}
    return dict(keep, missed_pairs=x['pairs']['eligible']['missed'], true_pairs=x['pairs']['eligible']['total'], median_position_error_m=x['error_median'].get('pos_err_m'), met=all(x['targets_met'].values()), commit=x['provenance']['commit'])


def seconds(run, od):
    images, orbit = read(run / 'images-timing.json'), read(od / 'timing.json')
    return dict(images=images['images'], images_s=images['wall_s'], images_workers=images['workers'], orbits_s=orbit['wall_s'], orbits_workers=orbit['workers'], total_s=round(images['wall_s'] + sum(orbit['wall_s'].values()), 1))


def report(name, noise, t, compared):
    say = lambda x: '相同' if x else '**不同**'  # noqa: E731
    s, o = t['spots'], t['orbits']; a, b = t['seconds']['cpu'], t['seconds']['card']
    yield from (f'# 顯示卡與 CPU：{name}（{"沒有雜訊" if noise == "clean" else "有雜訊"}）', '')
    if noise == 'clean':
        only_single = not t['same'] and s['same'] and t['same_07'] and o['same_tracklets'] and not o['only_one_has'] and not o['joined']['different']
        yield f'**{"結果相同" if t["same"] else "光點、tracklet、分組、兩段以上的軌道與 07 的成績相同；有 " + str(len(o["single"]["different"])) + " 條單段軌道不同（見下）" if only_single else "結果不同"}**。門檻：方向 {DIRECTION:g} rad、σ {SIGMA:g}（相對）、每條軌道（包括單段的）的位置與速度 {ORBIT:g} 個標準差、變異數 {ORBIT:g}（相對）、chi2 {CHI2:g}、07 每一列的通過與否相同。'
    else:
        yield '兩邊的雜訊亂數不同，光點與軌道本來就不會逐一相同；這裡只並列數量與成績。統計比較用 `compare_image_runs.py`。'
    yield from ('', '| | CPU | 顯示卡 | |', '|---|---|---|---|', f'| 影像 | {a["images"]} | {b["images"]} | {say(a["images"] == b["images"])} |', f'| 給 M2 的光點 | {s["cpu"]} | {s["card"]} | {say(s["same"]) if compared else ""}' + (f'；方向最多差 {s["largest_direction_rad"]:.1e} rad' if compared and 'largest_direction_rad' in s else '') + ' |')
    yield f'| tracklet | {o["tracklets"][0]} | {o["tracklets"][1]} | {say(o["same_tracklets"]) if compared else ""} |'
    yield f'| 軌道（其中由兩段以上組成） | {o["objects"][0]}（{o["from_two_or_more"][0]}） | {o["objects"][1]}（{o["from_two_or_more"][1]}） | {say(o["same"]) if compared else ""} |'
    if compared and 'joined' in o:
        yield from ('', '| 軌道，最大差異 | 比較 | 不同 | 位置 | 速度 | 位置 / σ | 速度 / σ | 變異數 | chi2 |', '|---' * 9 + '|')
        for k, title in (('joined', '兩段以上'), ('single', '單段')):
            x = o[k]; number = lambda v: '無法比較' if isinstance(v, str) else f'{v:.1e}'  # noqa: E731
            yield f'| {title} | {x["compared"]} | {len(x["different"])} | {number(x["position_m"])} m | {number(x["velocity_m_s"])} m/s | ' + ' | '.join(number(x[c]) for c in ('position_sigma', 'velocity_sigma', 'covariance_relative', 'chi2')) + ' |'
        yield from ('', f'只有一邊有的物體：{o["only_one_has"]}。' + (f'不同的單段 tracklet：{o["single"]["different"]}。單段的軌道是 M3 的候選，輸入只改最後一個位元時 CPU 自己也會換答案（02 第 5 節）；07 的成績不用它們。' if o['single']['different'] else ''))
    yield from ('', '## 07 第 3 節的項目', '', *markdown({'CPU': t['scores']['cpu'], '顯示卡': t['scores']['card']}, t['scores']['cpu']['targets']))
    yield from ('', '## 時間（秒）', '', '| | CPU | 顯示卡 | 倍數 |', '|---|---|---|---|', f'| 影像與 M1 | {a["images_s"]:.0f}（{a["images_workers"]} 個程序） | {b["images_s"]:.0f}（{b["images_workers"]} 個程序） | {a["images_s"] / max(b["images_s"], 1e-9):.1f} |')
    for k in ('M2', 'M3', 'M4', 'M5'):
        x, y = a['orbits_s'].get(k), b['orbits_s'].get(k)
        yield f'| {k} | {x:.1f} | {y:.1f} | {x / max(y, 1e-9):.1f} |'
    yield from (f'| 合計 | {a["total_s"]:.0f} | {b["total_s"]:.0f} | {a["total_s"] / b["total_s"]:.1f} |', '', f'M2–M5 的程序數：CPU {a["orbits_workers"]}，顯示卡 {b["orbits_workers"]}。版本：CPU 的成績 {t["scores"]["cpu"]["commit"][:7]}，顯示卡 {t["scores"]["card"]["commit"][:7]}。時間受同時執行的其他工作影響。')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--world', type=Path, required=True); ap.add_argument('--cpu', type=Path, required=True, help='finished output of run_image_chain.py on the CPU'); ap.add_argument('--stars', type=Path, required=True); ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--noise', choices=['clean', 'noisy'], default='clean'); ap.add_argument('--workers', type=int, default=2); ap.add_argument('--cpu-timing', type=Path, help='images-timing.json of the CPU, when its spots were scored again elsewhere'); ap.add_argument('--release', type=Path, help='release record of the lab job; only for sealed seeds')
    a = ap.parse_args(argv)
    from tools.release import check_world        # decides only whether to start
    check_world(a.world / 'scenario.json', a.release)
    try:
        cpu = a.cpu / a.noise / 'od'; missing = [str(p) for p in (a.cpu / 'chain.json', a.cpu / a.noise / 'detections.npz', *(cpu / x for x in ('tracks.bin', 'catalogue.json', 'timing.json', 'score.json', 'losses.json'))) if not p.is_file()]
        if missing:
            raise ValueError(f'the CPU run is not finished: {", ".join(missing)}')
        settings = read(a.cpu / 'chain.json')['settings']; a.output.mkdir(parents=True, exist_ok=True)
        if settings.get('images_made_on'):
            raise ValueError(f'{a.cpu} was made on a graphics card')
        if code := run_image_chain.main(arguments(a, settings, a.noise)):
            return code
        run = a.output / 'run'; card = run / a.noise / 'od'; mine = read(run / 'chain.json')['settings']; settings = dict(settings, sensors={a.noise: settings['sensors'][a.noise]})
        if other := same_settings(settings, mine):
            raise ValueError(f'the two runs differ in {", ".join(other)}')
        images = a.cpu_timing.parent if a.cpu_timing else a.cpu
        t = dict(spots=spots(a.cpu / a.noise / 'detections.npz', run / a.noise / 'detections.npz'), orbits=orbits(cpu, card), scores=dict(cpu=scores(cpu / 'score.json'), card=scores(card / 'score.json')), seconds=dict(cpu=seconds(images, cpu), card=seconds(run, card)))
        x, y = t['scores'].values()
        if (x['limits'], x['targets']) != (y['limits'], y['targets']):
            raise ValueError('the two runs were scored with other limits')
        judged = t['scores']; t['same_07'] = all(judged['cpu'][k] == judged['card'][k] for k in ('eligible', 'found', 'pair_precision', 'orbit_pass', 'parameter_pass', 'missed_pairs', 'targets_met'))
        t['same'] = bool(t['spots']['same'] and t['orbits']['same'] and t['same_07']) if a.noise == 'clean' else None
        (a.output / 'compare.md').write_text('\n'.join(report(a.world.name, a.noise, t, a.noise == 'clean')) + '\n', encoding='utf-8', newline='\n')
        (a.output / 'compare.json').write_text(json.dumps(dict(schema=SCHEMA, provenance=git_state(ROOT.parent), noise=a.noise, passed=t['same'], **t), ensure_ascii=False, indent=1) + '\n', encoding='utf-8', newline='\n')
    except (ValueError, OSError, KeyError, RuntimeError) as error:
        print(f'ERROR: {type(error).__name__}: {error}', file=sys.stderr)
        return 1
    print((a.output / 'compare.md').read_text(encoding='utf-8'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
