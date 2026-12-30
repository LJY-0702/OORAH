"""Where the image chain loses objects (V2-05). Scorer side: reads truth. Called by run_image_chain.py; alone it scores again:

    python -B Simulation/tools/score_image_chain.py --run <run_image_chain output> --noise clean --world <designed world> --output <new file>

The chain writes <run>/<noise>/od/losses.json (bastion.image-losses/1). A world that is not the one of the run is refused, and no
file is ever replaced. The passes listed are those of each camera: one target crossing one camera. Where they are counted against
three, cameras of one satellite make one pass together, as in the score (od/scoring.py).
A pass survives a stage when, in this order:
  frame_plan   the plan has at least m2.MIN_DETECTIONS images of it
  brightness   in as many of them its light reaches 5 sigma of the detector noise for a still spot (no detector could do better)
  M1           M1 found it in as many images
  M2           a tracklet shows it
  M3           that tracklet has a candidate orbit, or M4 joined it to an orbit without one
  M4           that tracklet is in the orbit that counts for the object (score_od.py)
  M5           every parameter of that orbit is within its limit
An object is lost at the first stage that leaves it fewer than three passes; at M4 when it is not found; at M5 when a limit is exceeded.
A pair of passes is lost at the first stage that loses one of the two; at M4 when they are not in one group.
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from adapter import sensor_model  # noqa: E402
from adapter.provenance import git_state, sha256_file  # noqa: E402
from od import data, m2, scoring  # noqa: E402
from tools.score_od import DEFAULT_CONFIG  # noqa: E402

SCHEMA = 'bastion.image-losses/1'
STAGES = ('frame_plan', 'brightness', 'M1', 'M2', 'M3', 'M4', 'M5')
LONG_S, LONG_EVENTS, LONG_OBSERVERS = 10.0, 3, 2        # conditions of 07 section 3
AROUND_TARGET, TARGET_FREE = 1, 2


def runs(frames, gap):
    """(first, last) index of each run of sorted frames without a larger gap."""
    cut = np.flatnonzero(np.r_[True, np.diff(frames) > gap])
    return list(zip(cut.tolist(), (np.r_[cut[1:], len(frames)] - 1).tolist())) if len(frames) else []


def magnitudes(folder):
    return np.concatenate([_column(p, 'apparent_mag') for p in sorted(Path(folder).glob('truth-*.npz'))])


def _column(path, name):
    with np.load(path) as z:
        return z[name]


def bright_objects(truth, mag, limit, window):
    """Objects with enough long events when only frames brighter than the limit count."""
    events = {}
    for (observer, instance), rows in truth.rows.items():
        rows = rows[(truth.frame[rows] >= window[0]) & (truth.frame[rows] < window[1]) & (mag[rows] < limit)]
        f = truth.frame[rows]
        events.setdefault(instance, []).extend((int(truth.satellite[observer]), f[a] / truth.fps, f[b] / truth.fps) for a, b in runs(f, data.pass_gap_frames(truth.fps)) if (f[b] - f[a]) / truth.fps >= LONG_S)
    return {i for i, o in events.items() if data.count_spans(o) >= LONG_EVENTS and len({x[0] for x in o}) >= LONG_OBSERVERS}


def detectable_electrons(sensor):
    """Light of a still spot at 5 sigma: of rounding alone in clean images, of all noise otherwise."""
    if sensor.settings['noise']:
        return float(sensor.electrons(sensor.limiting_magnitude(5.0)))
    return 5 * math.sqrt(sensor.gain**2 / 12 * 4 * math.pi * (sensor.sigma**2 + 1 / 12))


def losses(truth, mag, table, images, tracklets, candidates, catalogue, score, needed, light, fps, limits, only=None):
    """The loss table. table: rows observer, frame, instance, electrons, hit (one per target and image). only: the objects of a plan made for a few."""
    first, end = (round(t * fps) for t in catalogue['provenance']['settings']['window_s'])
    eligible = {i for i, n in truth.sightings(first, end).items() if n >= score['config_min_sightings'] and (only is None or i in only)}
    imaged = {}
    for o, f, *_ in images.tolist():
        imaged.setdefault(o, []).append(f)
    imaged = {o: np.sort(f) for o, f in imaged.items()}
    lit = {}
    order = np.lexsort((table[:, 1], table[:, 2], table[:, 0]))
    for row in table[order]:
        lit.setdefault((int(row[0]), int(row[2])), []).append(row)
    lit = {k: np.array(v) for k, v in lit.items()}

    shown = truth.shown(tracklets, scoring.fainter_of(catalogue))
    group_of = {m: k for k, e in enumerate(catalogue['orbits']) for m in e['tracklets']}
    best = {x['instance_id']: x for x in score['objects']}
    passes = []
    for (observer, instance), rows in truth.rows.items():
        rows = rows[(truth.frame[rows] >= first) & (truth.frame[rows] < end)]
        for a, b in runs(truth.frame[rows], data.pass_gap_frames(fps)):
            f0, f1 = truth.frame[rows[a]], truth.frame[rows[b]]
            mine = imaged.get(observer, np.zeros(0)); planned = int(((mine >= f0) & (mine <= f1)).sum())
            x = lit.get((observer, instance), np.zeros((0, 5))); x = x[(x[:, 1] >= f0) & (x[:, 1] <= f1)]
            own = [k for k, t in enumerate(tracklets) if shown[k] == instance and t.observer == observer and t.t_start * fps <= f1 + 0.5 and t.t_end * fps >= f0 - 0.5]
            solved = [k for k in own if len(candidates[k].chi2)]; orbit = best.get(instance)
            joined = [k for k in own if orbit and k in catalogue['orbits'][orbit['orbit']]['tracklets']]
            ok = [planned >= needed, (x[:, 3] >= light).sum() >= needed, (x[:, 4] > 0).sum() >= needed, bool(own), bool(solved or joined), bool(joined), bool(joined) and not orbit['failed']]
            lost = next((s for s, fine in zip(STAGES, ok) if not fine), None)
            passes.append(dict(observer=observer, instance_id=instance, first_frame=int(f0), last_frame=int(f1), images=planned, lit=int((x[:, 3] >= light).sum()),
                               found=int((x[:, 4] > 0).sum()), tracklets=own, groups=sorted({group_of[k] for k in own}), candidates=bool(solved), lost=lost, mag=round(float(np.median(mag[rows[a:b + 1]])), 2)))
    by_object = {}
    for p in passes:
        by_object.setdefault(p['instance_id'], []).append(p)
    rank = {None: len(STAGES), **{s: k for k, s in enumerate(STAGES)}}
    least = score['config_min_sightings']

    def object_stage(i):
        for k, s in enumerate(STAGES[:5]):
            if data.count_spans((int(truth.satellite[p['observer']]), p['first_frame'] / fps, p['last_frame'] / fps) for p in by_object[i] if rank[p['lost']] > k) < least:
                return s
        return 'M4' if i not in best else 'M5' if best[i]['failed'] else None

    lost_at = {i: object_stage(i) for i in eligible}

    def pair_table(chosen):
        count = Counter(); total = joined = 0
        for i in chosen:
            x = by_object[i]
            for a in range(len(x)):
                for b in range(a):
                    total += 1; stage = min(rank[x[a]['lost']], rank[x[b]['lost']])
                    if stage < STAGES.index('M4'):
                        count[STAGES[stage]] += 1
                    elif set(x[a]['groups']) & set(x[b]['groups']):
                        joined += 1
                    else:
                        count['M4'] += 1
        return dict(total=total, joined=joined, stages={s: count[s] for s in STAGES[:-1]})

    def precision(chosen):
        """Of the pairs of tracklets in one orbit that involve these objects, the share that shows one object."""
        same = pairs = 0
        for e in catalogue['orbits']:
            names = [shown[m] if shown[m] is not None else -1 - m for m in e['tracklets']]
            for a in range(len(names)):
                for b in range(a):
                    if names[a] in chosen or names[b] in chosen:
                        pairs += 1; same += names[a] == names[b]
        return same / pairs if pairs else None

    subsets = []
    for limit in (None, *limits):      # counting only frames brighter than this
        chosen = eligible if limit is None else eligible & bright_objects(truth, mag, limit, (first, end))
        good = [best[i] for i in sorted(chosen) if i in best]; n = len(chosen)
        subsets.append(dict(brighter_than=limit, eligible=n, found=len(good), pair_precision=precision(chosen), orbit_passed=sum(not x['failed'] for x in good),
                            parameter_pass={k: sum(k not in x['failed'] for x in good) / n if n else None for k in score['limits']},
                            median_pos_err_m=float(np.median([x['pos_err_m'] for x in good])) if good else None,
                            lost={s: sum(lost_at[i] == s for i in chosen) for s in STAGES}, pairs=pair_table(chosen)))
    everything = subsets[0]; of_eligible = [p for p in passes if p['instance_id'] in eligible]
    split = [len(p['tracklets']) - 1 for p in passes if len(p['tracklets']) > 1]
    stray = [k for k, i in enumerate(shown) if i is None]
    free = images[images[:, 2] == TARGET_FREE]; keys = {(o, f) for o, f, *_ in free.tolist()}
    return dict(objects=dict(eligible=len(eligible), passed=sum(s is None for s in lost_at.values()), stages=everything['lost']), pairs=everything['pairs'], subsets=subsets,
                passes=dict(total=len(of_eligible), survived=sum(p['lost'] is None for p in of_eligible), stages={s: sum(p['lost'] == s for p in of_eligible) for s in STAGES},
                            without_candidate=sum(bool(p['tracklets']) and not p['candidates'] for p in of_eligible)),
                tracklets=dict(total=len(tracklets), extra_by_split=sum(split), false=len(stray), false_in_groups=sum(len(catalogue['orbits'][group_of[k]]['tracklets']) > 1 for k in stray),
                               false_in_target_free=sum((tracklets[k].observer, round(tracklets[k].t_start * fps)) in keys for k in stray)),
                list=dict(passes=[dict(p, tracklets=[int(k) for k in p['tracklets']]) for p in passes], objects={str(i): lost_at[i] for i in sorted(eligible)}))


def m1_numbers(truth_rows, alarms, images, scale, step, step_s):
    """Accuracy of M1 in arcsec at the image centre, the part that stays the same during a pass, and false alarms."""
    observer, frame, instance, hit, du, dv, sigma = truth_rows
    e = np.stack([du, dv], 1)[hit] * scale; o, f, i, s = observer[hit], frame[hit], instance[hit], sigma[hit] * scale
    order = np.lexsort((f, i, o)); e, o, f, i, s = e[order], o[order], f[order], i[order], s[order]
    cut = np.flatnonzero(np.r_[True, (np.diff(o) != 0) | (np.diff(i) != 0) | (np.diff(f) > data.pass_gap_frames(step / step_s))]) if len(o) else np.zeros(0, int)
    bias, scatter, dof = [], 0.0, 0
    for a, b in zip(cut, np.r_[cut[1:], len(o)]):
        if b - a >= 5:
            x = e[a:b]; bias.append((*x.mean(0), b - a)); scatter += ((x - x.mean(0))**2).sum(); dof += 2 * (b - a - 1)
    random = math.sqrt(scatter / dof) if dof else None
    bias = np.array(bias).reshape(-1, 3); free = images[:, 2] == TARGET_FREE
    return dict(targets=len(hit), found=int(hit.sum()), rms_arcsec=float(np.sqrt((e**2).mean())) if len(e) else None, median_sigma_arcsec=float(np.median(s)) if len(s) else None,
                pull=float(np.sqrt(((e / s[:, None])**2).mean())) if len(e) else None, passes_with_5=len(bias), random_arcsec=random,
                pass_bias_rms_arcsec=float(np.sqrt((bias[:, :2]**2).mean())) if len(bias) else None,
                pass_bias_expected_from_random_arcsec=float(np.sqrt((random**2 / bias[:, 2]).mean())) if len(bias) else None,
                false_alarms_per_image=float(alarms.mean()), false_alarms_per_target_free_image=float(alarms[free].mean()) if free.any() else None,
                target_free_images=int(free.sum()), target_free_camera_hours=float(free.sum() * step_s / 3600))


def check_world(settings, world):
    """Every input the run recorded must be the same file in this world."""
    for x in settings['inputs']:
        path = world / ('measurements/ideal' if x['file'].startswith(('l1-', 'truth-')) else 'native' if x['file'] == 'trajectory.bin' else '') / x['file']
        if not path.is_file() or sha256_file(path) != x['sha256']:
            raise ValueError(f'{world}: {x["file"]} is not the file this run was made from ({settings["world"]})')


def write(run, noise, world, config=DEFAULT_CONFIG, limits=None, result_name='od', output=None):
    """limits: magnitudes of the subsets; default: where a still spot reaches 5 sigma of the detector noise, and one magnitude brighter."""
    run, world = Path(run), Path(world); od = run / noise / result_name; output = Path(output) if output else od / 'losses.json'
    if output.exists():
        raise ValueError(f'{output} exists; give --output <new file>')
    settings = json.loads((run / 'chain.json').read_text(encoding='utf-8'))['settings']; check_world(settings, world)
    scenario = json.loads((world / 'scenario.json').read_text(encoding='utf-8')); fps = scenario['fps']; folder = world / 'measurements/ideal'
    truth = scoring.Truth(folder, world / 'scenario.json', world / 'native/trajectory.bin'); mag = magnitudes(folder)
    catalogue = data.read_catalogue(od / 'catalogue.json'); tracklets, candidates, _ = data.read_tracks(od / 'tracks.bin')
    score = json.loads((od / 'score.json').read_text(encoding='utf-8')); score['config_min_sightings'] = json.loads(Path(config).read_text(encoding='utf-8'))['min_sightings']
    with np.load(run / 'truth-images.npz') as z:
        rows, images, names = z['truth'], z['images'], z['noises'].tolist()
    k = names.index(noise); at = 8 + 4 * k; hit = rows[:, at] > 0
    sensor = sensor_model.Sensor(scenario['observers'][0]['camera'], dict(settings['sensors'][noise], aperture_m=settings['aperture_m'])); light = detectable_electrons(sensor)
    table = np.column_stack([rows[:, :3], rows[:, 6], hit]); step = settings['frame_plan']['every']
    limits = limits or [round(sensor.limiting_magnitude(5.0) - k, 1) for k in (0, 1)]
    result = losses(truth, mag, table, images, tracklets, candidates, catalogue, score, m2.MIN_DETECTIONS, light, fps, limits, settings['frame_plan'].get('objects')); fixed = run / noise / 'fixed-lights.npz'
    if fixed.is_file():
        with np.load(fixed) as z:
            about = json.loads(str(z['meta'])); used = catalogue['provenance']['settings'].get('fixed_lights', {}); result['fixed_lights'] = dict(count=about['count'], per_image=about['count'] / about['images'], used_for_orbits=used.get('used_for_orbits', 0), tracklets=used.get('tracklets', 0))
    spots = m1_numbers((*(rows[:, c].astype(np.int64) for c in range(3)), hit, *(rows[:, at + c] for c in (1, 2, 3))), images[:, 3 + k], images, math.degrees(1 / sensor.f) * 3600, step, step / fps)
    result = dict(schema=SCHEMA, provenance=git_state(ROOT.parent), noise=noise, aperture_m=settings['aperture_m'], world=settings['world'], frame_plan=settings['frame_plan'],
                  detectable_mag=round(-2.5 * math.log10(light / sensor.v0_e), 2), m1=spots, **result)
    output.write_text(json.dumps(result, indent=1, allow_nan=False), encoding='utf-8')
    return result


def report(r):
    def percent(x):
        return 'none' if x is None else f'{100 * x:.1f}%'

    def number(x, form='.1f'):
        return 'none' if x is None else format(x, form)
    m, t, p = r['m1'], r['tracklets'], r['passes']
    yield f'{r["world"]}, {1000 * r["aperture_m"]:g} mm, {r["noise"]}, detectable to V {r["detectable_mag"]}'
    for s in r['subsets']:
        name = 'all eligible' if s['brighter_than'] is None else f'brighter than V {s["brighter_than"]:g}'
        n = max(1, s['eligible']); worst = min((x for x in s['parameter_pass'].values() if x is not None), default=None)
        yield (f'{name:<19} found {s["found"]}/{s["eligible"]} ({percent(s["found"] / n)}), pairs right {percent(s["pair_precision"])}, orbits {s["orbit_passed"]}/{s["eligible"]} '
               f'({percent(s["orbit_passed"] / n)}), worst parameter {percent(worst)}, median position error {number(s["median_pos_err_m"])} m')
        yield '    objects lost at ' + ', '.join(f'{k} {v}' for k, v in s['lost'].items()) + f'; pairs {s["pairs"]["joined"]}/{s["pairs"]["total"]} joined, lost at ' + ', '.join(f'{k} {v}' for k, v in s['pairs']['stages'].items())
    yield f'passes of eligible objects {p["survived"]}/{p["total"]}, lost at ' + ', '.join(f'{k} {v}' for k, v in p['stages'].items()) + f'; {p["without_candidate"]} tracklets had no candidate orbit'
    yield (f'M1: {m["found"]}/{m["targets"]} targets, rms {number(m["rms_arcsec"])}", random {number(m["random_arcsec"])}", bias per pass {number(m["pass_bias_rms_arcsec"])}" '
           f'(random part alone would give {number(m["pass_bias_expected_from_random_arcsec"])}"), pull {number(m["pull"], ".2f")}, '
           f'false alarms per image {number(m["false_alarms_per_image"], ".3f")}, on {m["target_free_images"]} target-free images {number(m["false_alarms_per_target_free_image"], ".3f")}')
    yield (f'M2: {t["total"]} tracklets, {t["extra_by_split"]} extra by splits, {t["false"]} false ({t["false_in_target_free"]} in {m["target_free_camera_hours"]:.2f} target-free camera hours), '
           f'{t["false_in_groups"]} false ones joined to others by M4')
    if 'fixed_lights' in r:
        yield f'{r["fixed_lights"]["count"]} fixed lights ({r["fixed_lights"]["per_image"]:.3f} per image): {r["fixed_lights"]["used_for_orbits"]} of them move and are used, in {r["fixed_lights"]["tracklets"]} tracklets'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--run', type=Path, required=True); ap.add_argument('--noise', choices=['clean', 'noisy'], required=True)
    ap.add_argument('--world', type=Path, required=True); ap.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    ap.add_argument('--mag-limits', type=float, nargs='+'); ap.add_argument('--result', default='od'); ap.add_argument('--output', type=Path); a = ap.parse_args(argv)
    try:
        print('\n'.join(report(write(a.run, a.noise, a.world, a.config, a.mag_limits, a.result, a.output))))
    except (ValueError, OSError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
