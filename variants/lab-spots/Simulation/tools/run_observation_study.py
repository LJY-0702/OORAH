"""Study B (issue #62): how the observing conditions change coverage, orbits and predictions. One factor at a time, from ideal measurements.

    python -B Simulation/tools/run_observation_study.py --worlds <world of seed 201> <202> <203> --output <folder> [--workers N]
    python -B Simulation/tools/run_observation_study.py --worlds <any world but the acceptance ones> --output <folder> --smoke 6

Levels, seeds and metrics come from tools/observation_study_plan.json; reasons and definitions: docs/research/observation-study-2026.md.
The same command again continues an interrupted run; with another plan, world or program it is refused. --smoke N keeps N targets, the
first and last level of each factor and one noise seed: it shows that the tool works, its numbers mean nothing.

How: M2 and M3 run once per world, noise level and noise seed. Fewer observers and dropped arcs leave out whole tracklets after that,
which gives what M2 and M3 would have given (they work camera by camera and tracklet by tracklet). M4 and M5 run for every case.
Truth is read by evaluate() only, through od/scoring.py.

Output: study.json (every point, summaries; the same bytes for the same input), report.md, curves/*.svg, timing.json, settings.json,
<world>/tracks-*.bin and <world>/<case>/ (catalogue.json, record.json).
"""
import argparse
import ast
import hashlib
import json
import math
from pathlib import Path
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from adapter.provenance import git_state, progress, sha256_file  # noqa: E402
from od import data, ideal, m2, m3, m4, m5, scoring  # noqa: E402
from od.parallel import DEFAULT_WORKERS  # noqa: E402
from tools.score_m1_sensor import seed_of  # noqa: E402
from tools.score_od import DEFAULT_CONFIG  # noqa: E402

SCHEMA, PLAN_SCHEMA = 'bastion.observation-study/1', 'bastion.observation-study-plan/1'
PLAN = Path(__file__).with_name('observation_study_plan.json')
FACTORS = ('observers', 'arc_share', 'noise_arcsec')
STAGE = '研究 B'
RECORD = 'designed-world.json'


# ---- the experiment: nothing here knows which target a detection shows ----

def cases_of(plan):
    """{(observers, arc share, noise)}: one factor at a time around the baseline, sorted."""
    base = plan['baseline']
    return sorted({tuple(dict(base, **{factor: level})[k] for k in FACTORS) for factor in FACTORS for level in plan['factors'][factor]})


def chosen_observers(count, seed, number):
    """The first `number` cameras of one random order, so a smaller set is part of every larger one."""
    return set(np.random.default_rng(seed).permutation(count)[:number].tolist())


def arc_number(tracklet, seed, fps):
    """A number from 0 to 1 that belongs to this arc, whatever the noise and the other arcs; the arc stays when it is below the share."""
    return float(np.random.default_rng([seed, tracklet.observer, round(tracklet.t_start * fps)]).random())


def kept(tracklets, case, plan, count, fps):
    """Positions of the arcs of one case."""
    cameras = chosen_observers(count, plan['selection_seed'], case[0])
    return [k for k, x in enumerate(tracklets) if x.observer in cameras and arc_number(x, plan['selection_seed'], fps) < case[1]]


def make_tracks(path, folder, scenario, trajectory, window, noise, seed, workers, report):
    """M2 and M3 on all observers. The noise of one seed is the same set of numbers times the noise level."""
    fps, objects, observers = ideal.read_scenario(scenario)
    z = ideal.read_measurements(folder, window[0] * fps, window[1] * fps, fps, noise, seed)
    tracklets, _ = m2.link(z, ideal.read_observers(trajectory, objects, observers, window[1], ideal.read_satellites(scenario)), fps)
    candidates = m3.find_candidates(tracklets, workers=workers, progress=report)
    part = path.with_suffix('.tmp'); data.write_tracks(part, tracklets, candidates, dict(provenance=dict(seed=seed, settings=dict(noise_arcsec=noise, window_s=window)))); part.replace(path)


def make_catalogue(path, tracks, positions, tracklets, candidates, window, workers, report):
    """M4 and M5 on the arcs of one case."""
    chosen = [tracklets[k] for k in positions]; groups = m4.associate(chosen, [candidates[k] for k in positions], workers=workers, progress=report) if chosen else []
    data.write_catalogue(path, m5.refine(chosen, groups) if chosen else [], dict(settings=dict(window_s=window), arcs=positions), dict(file=tracks.name, sha256=sha256_file(tracks)))


# ---- scoring: the only part that reads truth ----

def evaluate(truth, tracklets, shown, positions, catalogue, config):
    """What one case shows of every target. shown: the target of every arc, from Truth.shown()."""
    result = scoring.score(catalogue, [tracklets[k] for k in positions], truth, config); arcs = {}
    for k in positions:
        if shown[k] is not None:
            arcs.setdefault(shown[k], []).append((tracklets[k].t_start, tracklets[k].t_end))
    gaps = []
    for spans in arcs.values():
        end = None
        for a, b in sorted(spans):
            if end is not None:
                gaps.append(max(0.0, a - end) / 60)
            end = b if end is None else max(end, b)
    return dict(arcs=len(positions), covered=sorted(arcs), revisit_min=float(np.median(gaps)) if gaps else None,
                objects={str(x['instance_id']): {k: x[k] for k in ('pos_err_m', 'vel_err_m_s', 'pos_3h_err_m')} for x in result['objects']})


def spread(values):
    values = [x for x in values if x is not None]
    return dict(n=len(values), p16=None, p50=None, p84=None) if not values else dict(n=len(values), **{f'p{p}': float(np.percentile(values, p)) for p in (16, 50, 84)})


def share(part, whole):
    return len(part) / len(whole) if whole else None


def points_of(factor, levels, records, targets, often, metrics):
    """One world and noise seed: a point per level. records: {level: evaluate()}; often: targets the full constellation sees often enough."""
    seen = set.intersection(*(set(records[x]['covered']) for x in levels)); solved = {x: {int(i) for i in records[x]['objects']} for x in levels}; always = set.intersection(*solved.values()); out = []
    errors = [m for m in metrics if m not in ('coverage', 'orbit_success')]
    for x in levels:
        r = records[x]; value = lambda i, m: r['objects'][str(i)].get(m)  # noqa: E731
        out.append(dict(level=x, arcs=r['arcs'], revisit_min=r['revisit_min'], targets=len(targets), covered=len(set(r['covered']) & targets), coverage=share(set(r['covered']) & targets, targets),
                        seen_at_every_level=len(seen), orbits=len(solved[x] & seen), without_orbit=len(seen - solved[x]), orbit_success=share(solved[x] & seen, seen),
                        orbit_success_of_often_seen=share(solved[x] & seen & often, seen & often),
                        errors={m: spread([value(i, m) for i in sorted(solved[x])]) if m != 'conjunction_distance_err_m' else None for m in errors},      # None: od/conjunction.py is not connected yet, see the plan
                        errors_same_targets={m: spread([value(i, m) for i in sorted(always)]) if m != 'conjunction_distance_err_m' else None for m in errors}))
    return out


def over_runs(points):
    """Median and range over worlds and noise seeds, per level."""
    out = []
    for x in dict.fromkeys(p['level'] for p in points):
        mine = [p for p in points if p['level'] == x]; row = dict(level=x, runs=len(mine))
        numbers = {k: [p[k] for p in mine] for k in ('coverage', 'orbit_success', 'orbit_success_of_often_seen', 'revisit_min', 'without_orbit')}
        numbers.update({m: [p['errors_same_targets'][m] and p['errors_same_targets'][m]['p50'] for p in mine] for m in mine[0]['errors_same_targets']})
        for k, v in numbers.items():
            v = [a for a in v if a is not None]; row[k] = dict(median=float(np.median(v)), min=min(v), max=max(v)) if v else None
        out.append(row)
    return out


# ---- output ----

def curve(path, title, points, value):
    """One SVG: a dot per run, a line through the medians; logarithmic when the values span more than a factor of ten."""
    xy = [(p['level'], value(p), p['world'], p['noise_seed']) for p in points if value(p) is not None]
    if not xy:
        return False
    log = min(y for _, y, *_ in xy) > 0 and max(y for _, y, *_ in xy) > 10 * min(y for _, y, *_ in xy); f = math.log10 if log else float
    levels = sorted({x for x, *_ in xy}); low, high = min(f(y) for _, y, *_ in xy), max(f(y) for _, y, *_ in xy); pad = 0.08 * (high - low) or abs(high) * 0.1 or 1; low, high = low - pad, high + pad
    px = lambda x: 90 + 440 * (levels.index(x) + 0.5) / len(levels)  # noqa: E731
    py = lambda y: 300 - 250 * (f(y) - low) / (high - low)  # noqa: E731
    worlds = list(dict.fromkeys(w for *_, w, _ in xy)); colour = ('#1f6fb4', '#c4551d', '#2d8a57', '#7a4fb5', '#8a6d1a')
    dots = ''.join(f'<circle cx="{px(x):.1f}" cy="{py(y):.1f}" r="4" fill="{colour[worlds.index(w) % 5]}" fill-opacity=".7"><title>{w}, noise seed {s}: {y:.4g}</title></circle>' for x, y, w, s in xy)
    line = ' '.join(f'{px(x):.1f},{py(float(np.median([y for a, y, *_ in xy if a == x]))):.1f}' for x in levels)
    ticks = ''.join(f'<text x="82" y="{300 - 250 * k / 4 + 4:.1f}" text-anchor="end">{(10**(low + (high - low) * k / 4) if log else low + (high - low) * k / 4):.3g}</text>' for k in range(5))
    names = ''.join(f'<text x="{px(x):.1f}" y="320" text-anchor="middle">{x:g}</text>' for x in levels)
    path.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 560 340" font-family="sans-serif" font-size="12"><rect width="560" height="340" fill="#fff"/><text x="90" y="24" font-size="14">{title}{" (log)" if log else ""}</text>'
                    f'<path d="M90 50V300H530" fill="none" stroke="#555"/>{ticks}{names}<polyline points="{line}" fill="none" stroke="#333" stroke-width="1.5"/>{dots}</svg>\n', encoding='utf-8', newline='\n')
    return True


def report(study):
    show = lambda x, percent=False: '–' if x is None else (f'{100 * x["median"]:.1f}% ({100 * x["min"]:.1f}–{100 * x["max"]:.1f})' if percent else f'{x["median"]:.3g} ({x["min"]:.3g}–{x["max"]:.3g})')  # noqa: E731
    yield '# 研究 B：觀測條件' + ('（冒煙測試，數字沒有意義）' if study['smoke'] else ''); yield ''
    yield f'{len(study["worlds"])} 個世界、雜訊種子 {study["noise_seeds"]}。每格是跨組的中位數（最小–最大）。誤差只算每個大小都定出軌道的同一批目標。'
    for factor, part in study['factors'].items():
        metrics = [m for m in part['summary'][0] if m not in ('level', 'runs')]; yield ''; yield f'## {factor}'; yield ''
        yield '| 大小 | ' + ' | '.join(metrics) + ' |'; yield '|---' * (len(metrics) + 1) + '|'
        for row in part['summary']:
            yield f'| {row["level"]:g} | ' + ' | '.join(show(row[m], m.startswith(('coverage', 'orbit_success'))) for m in metrics) + ' |'
    yield ''; yield '尚未提供：' + '；'.join(f'`{k}`（{v}）' for k, v in study['waiting'].items())


# ---- running it ----

def smoke_plan(plan):
    return dict(plan, factors={k: sorted({v[0], v[-1]}, key=v.index) if plan['baseline'][k] in (v[0], v[-1]) else [plan['baseline'][k], v[-1]] for k, v in plan['factors'].items()}, noise_seeds=plan['noise_seeds'][:1])


def few_targets(folder, copy, ids):
    """The ideal measurements of these targets only: a smaller world for a smoke run."""
    copy.mkdir(parents=True, exist_ok=True)
    for path in ideal.measurement_files(folder):
        other = path.with_name(path.name.replace('l1-', 'truth-'))
        with np.load(path) as a, np.load(other) as b:
            keep = np.isin(b['instance_id'], ids); np.savez(copy / path.name, **{k: a[k][keep] for k in a.files}); np.savez(copy / other.name, **{k: b[k][keep] for k in b.files})


def programs():
    """Every file of the project that this program imports, directly or through another one, also inside functions. Read from the code, so no list can miss one."""
    found, todo = set(), [Path(__file__).resolve()]
    while todo:
        path = todo.pop()
        if path in found:
            continue
        found.add(path)
        for n in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))):
            if isinstance(n, ast.Import):
                names = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom):
                start = '.'.join(path.relative_to(ROOT).parts[:-n.level]) if n.level else ''; module = '.'.join(x for x in (start, n.module) if x)
                names = [module, *(f'{module}.{a.name}' for a in n.names)]
            else:
                continue
            for parts in (name.split('.') for name in names):
                files = [ROOT.joinpath(*parts[:k], '__init__.py') for k in range(1, len(parts) + 1)] + [ROOT.joinpath(*parts[:-1], parts[-1] + '.py')]
                todo += [f for f in files if f.is_file()]
    return sorted(p.relative_to(ROOT).as_posix() for p in found)


def content_sha256(value):
    """Of the content of a JSON file, whatever its line ends and spaces."""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def world_files(world):
    """Everything the study reads from a world, the truth of the scores included: {name in the world: path}."""
    names = ['scenario.json', 'native/trajectory.bin']
    for path in ideal.measurement_files(world / 'measurements/ideal'):
        names += [f'measurements/ideal/{path.name}', f'measurements/ideal/{path.name.replace("l1-", "truth-")}']
    return {name: world / name for name in names}


def fingerprint(world):
    """SHA-256 of all inputs. The record of the world counts without its times, so the same world built again is the same input."""
    found = {name: sha256_file(path) for name, path in world_files(world).items()}; path = world / RECORD
    if path.is_file():
        found[RECORD] = content_sha256({k: v for k, v in json.loads(path.read_text(encoding='utf-8')).items() if k not in ('wall_s', 'built_at')})
    return found


def check_world(world, inputs, spec, name):
    """Refuse a world without proof that it passed, was built from the spec of the plan, and still has exactly the files of that day."""
    if RECORD not in inputs:
        raise ValueError(f'{world} has no {RECORD}; the study needs worlds of build_designed_world.py')
    record = json.loads((world / RECORD).read_text(encoding='utf-8'))
    if record['status'] != 'passed':
        raise ValueError(f'{world}: {RECORD} says {record["status"]}, not passed')
    if record['spec'] != spec:
        parts = sorted(k for k in {*record['spec'], *spec} if record['spec'].get(k) != spec.get(k))
        raise ValueError(f'{world} was not built from {name}, the spec of the plan; different: {", ".join(parts)}')
    gone = sorted(k for k in record['outputs_sha256'] if k.startswith('measurements/ideal/') and k not in inputs)
    if gone:
        raise ValueError(f'{world}: {RECORD} lists files that are not here: {", ".join(gone)}')
    other = [k for k, v in inputs.items() if k != RECORD and record['outputs_sha256'].get(k) != v]
    if other:
        raise ValueError(f'{world}: not the files that {RECORD} describes: {", ".join(other)}')


def differences(old, new):
    """What changed since the run was started, down to the file of a world."""
    for key in new:
        if old.get(key) == new[key]:
            continue
        before = {w['seed']: w for w in old['worlds']} if key == 'worlds' else {}
        files = [f'seed {w["seed"]}: {name}' for w in new['worlds'] if w['seed'] in before for name in sorted({*w['inputs'], *before[w['seed']]['inputs']})
                 if w['inputs'].get(name) != before[w['seed']]['inputs'].get(name)] if key == 'worlds' else []
        if key == 'sources':
            files = sorted(name for name in {*old[key], *new[key]} if old[key].get(name) != new[key].get(name))
        yield f'{key} ({", ".join(files)})' if files else key


def run(a, plan):
    window, config = plan['world']['window_s'], json.loads(DEFAULT_CONFIG.read_text(encoding='utf-8')); cases = cases_of(plan); worlds, settings = [], []
    spec = None if a.smoke else json.loads((ROOT / plan['world']['spec']).read_text(encoding='utf-8'))  # a smoke run takes any world
    if plan['prediction_horizon_s'] != scoring.PREDICTION_S:
        raise ValueError(f'the scorer predicts {scoring.PREDICTION_S:g} s ahead, the plan says {plan["prediction_horizon_s"]} s')
    for world in a.worlds:
        seed = seed_of(world); scenario = json.loads((world / 'scenario.json').read_text(encoding='utf-8')); ids = sorted(x['instance_id'] for x in scenario['objects'])
        if a.smoke:
            ids = sorted(np.random.default_rng(plan['selection_seed']).choice(ids, min(a.smoke, len(ids)), replace=False).tolist())
        if max(plan['factors']['observers']) != len(scenario['observers']) and not a.smoke:
            raise ValueError(f'{world}: {len(scenario["observers"])} observers; the largest level must be the whole constellation')
        inputs = fingerprint(world)
        if not a.smoke:
            check_world(world, inputs, spec, plan['world']['spec'])
        worlds.append(dict(name=f'seed-{seed}', path=world, seed=seed, fps=float(scenario['fps']), count=len(scenario['observers']), targets=ids))
        settings.append(dict(seed=seed, targets=ids if a.smoke else len(ids), inputs=inputs))
    seeds = [w['seed'] for w in worlds]
    if len(set(seeds)) != len(seeds) or (not a.smoke and sorted(seeds) != sorted(plan['world']['seeds'])):
        raise ValueError(f'the plan needs the worlds of seeds {plan["world"]["seeds"]}, each once; got {seeds}')
    plan = dict(plan, baseline=dict(plan['baseline'])); settings = json.loads(json.dumps(dict(plan=plan, world_spec_sha256=spec and content_sha256(spec), smoke=a.smoke, worlds=settings, sources={k: sha256_file(ROOT / k) for k in programs()}, scoring=config)))
    a.output.mkdir(parents=True, exist_ok=True); path = a.output / 'settings.json'
    if path.is_file():
        old = json.loads(path.read_text(encoding='utf-8')); changed = list(differences(old, settings))
        if changed:
            raise ValueError(f'{a.output} was started with other {", ".join(changed)}; choose a new folder')
    elif any(a.output.iterdir()):
        raise ValueError(f'{a.output} holds other files; choose a new folder')
    else:
        path.write_text(json.dumps(settings, ensure_ascii=False, indent=1), encoding='utf-8')
    levels = sorted({c[2] for c in cases}); total = len(worlds) * len(plan['noise_seeds']) * (len(levels) + len(cases)); done, wall, points = 0, {}, {f: [] for f in FACTORS}
    for w in worlds:
        base = a.output / w['name']; folder = w['path'] / 'measurements/ideal'; files = w['path'] / 'scenario.json', w['path'] / 'native/trajectory.bin'; base.mkdir(exist_ok=True)
        if a.smoke:
            few_targets(folder, base / 'ideal', w['targets']); folder = base / 'ideal'
        truth = scoring.Truth(folder, *files)
        if not a.smoke:
            scoring.check_world_record(truth, folder, window, config['min_sightings'])
        often = {i for i, n in truth.sightings(round(window[0] * w['fps']), round(window[1] * w['fps'])).items() if n >= config['min_sightings']}
        for seed in plan['noise_seeds']:
            records = {}
            for noise in levels:
                def step(fraction, note):
                    progress(STAGE, done + 0.99 * fraction, total, f'{w["name"]} {note}')
                tracks = base / f'tracks-{noise:g}-{seed}.bin'; t = time.perf_counter()
                if not tracks.is_file():
                    make_tracks(tracks, folder, *files, window, noise, seed, a.workers, lambda f: step(f, f'M2、M3，{noise:g} 角秒'))
                    wall[f'{w["name"]}/{tracks.stem}'] = round(time.perf_counter() - t, 2)
                done += 1; tracklets, candidates, _ = data.read_tracks(tracks); shown = None
                for case in (c for c in cases if c[2] == noise):
                    out = base / f'{case[0]}-{case[1]:g}-{case[2]:g}-{seed}'; record = out / 'record.json'; t = time.perf_counter()
                    if not record.is_file():
                        out.mkdir(exist_ok=True); positions = kept(tracklets, case, plan, w['count'], w['fps'])
                        make_catalogue(out / 'catalogue.json', tracks, positions, tracklets, candidates, window, a.workers, lambda f: step(f, f'M4、M5，{case[0]} 顆、短弧 {case[1]:.0%}、{case[2]:g} 角秒'))
                        shown = shown or [truth.shown(x) for x in tracklets]
                        text = json.dumps(evaluate(truth, tracklets, shown, positions, data.read_catalogue(out / 'catalogue.json'), config), indent=1, allow_nan=False)
                        part = record.with_suffix('.tmp'); part.write_text(text, encoding='utf-8'); part.replace(record); wall[f'{w["name"]}/{out.name}'] = round(time.perf_counter() - t, 2)
                    records[case] = json.loads(record.read_text(encoding='utf-8')); done += 1
            for f in FACTORS:
                mine = {x: records[tuple(dict(plan['baseline'], **{f: x})[k] for k in FACTORS)] for x in plan['factors'][f]}
                points[f] += [dict(world=w['name'], noise_seed=seed, **p) for p in points_of(f, plan['factors'][f], mine, set(w['targets']), often, plan['metrics'][f])]
    study = dict(schema=SCHEMA, smoke=a.smoke, provenance=git_state(ROOT.parent), plan_sha256=sha256_file(a.plan), world_spec_sha256=settings['world_spec_sha256'], worlds=settings['worlds'], noise_seeds=plan['noise_seeds'], baseline=plan['baseline'], waiting=plan['waiting'],
                 factors={f: dict(points=points[f], summary=over_runs(points[f])) for f in FACTORS})
    (a.output / 'curves').mkdir(exist_ok=True)
    for f in FACTORS:
        for m in plan['metrics'][f]:
            curve(a.output / 'curves' / f'{f}-{m}.svg', f'{m} / {f}', points[f], lambda p: p[m] if m in p else (p['errors_same_targets'][m] or {}).get('p50'))
    (a.output / 'report.md').write_text('\n'.join(report(study)) + '\n', encoding='utf-8', newline='\n')
    if wall:
        (a.output / 'timing.json').write_text(json.dumps(dict(workers=a.workers, wall_s=wall), indent=1), encoding='utf-8')
    (a.output / 'study.json').write_text(json.dumps(study, ensure_ascii=False, indent=1, allow_nan=False) + '\n', encoding='utf-8', newline='\n'); progress(STAGE, total, total)      # last: its presence means complete


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--worlds', type=Path, nargs='+', required=True, help='folders of build_designed_world.py'); ap.add_argument('--output', type=Path, required=True); ap.add_argument('--plan', type=Path, default=PLAN)
    ap.add_argument('--workers', type=int, default=DEFAULT_WORKERS); ap.add_argument('--smoke', type=int, default=0, metavar='TARGETS')
    a = ap.parse_args(argv)
    try:
        plan = json.loads(a.plan.read_text(encoding='utf-8'))
        if plan.get('schema') != PLAN_SCHEMA or any(plan['baseline'][k] not in plan['factors'][k] for k in FACTORS):
            raise ValueError(f'{a.plan}: not a plan of {PLAN_SCHEMA}, or a baseline that is no level')
        run(a, smoke_plan(plan) if a.smoke else plan)
    except (ValueError, OSError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    print('\n'.join(report(json.loads((a.output / 'study.json').read_text(encoding='utf-8')))), flush=True); print(f'Done: {a.output}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
