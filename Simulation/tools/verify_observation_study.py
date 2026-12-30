"""Checks of the observing-conditions study (issue #62) on the small synthetic world of verify_image_chain.py. No Unreal, no git-ignored files.

  design        one factor at a time, at least four levels, no development or acceptance seeds, smaller sets inside larger ones
  same_as_less  leaving out arcs after M3 gives what M2 and M3 give when they only get those cameras
  noise         other noise levels move the directions by the same numbers, scaled; times and numbers of detections stay
  no_truth      other names in the truth files change no catalogue
  denominators  coverage counts all targets; orbit success the targets seen at every level, with those that got no orbit
  repeat        a second run and a run continued after an interruption give the same bytes; another plan or world is refused
  same_truth    a run continues only with the truth and the world record it started with, so scores of two truths never mix
  same_programs every module that is really loaded is in the fingerprint, and a change of any of them stops a continued run
  same_spec     a real run needs worlds that passed and were built from the spec of the plan, with exactly the files of their record
"""
import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter.provenance import sha256_file  # noqa: E402
from od import data, ideal, orbit  # noqa: E402
from tools import run_observation_study as study, run_od  # noqa: E402
from tools.verify_image_chain import IDS, SECONDS, SIGHTINGS, make_world  # noqa: E402
from tools.verify_od_chain import call  # noqa: E402

FAILED = []


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


def design(plan):
    cases = study.cases_of(plan); base = tuple(plan['baseline'][k] for k in study.FACTORS)
    check('one_factor_at_a_time', base in cases and all(sum(a != b for a, b in zip(c, base)) <= 1 for c in cases) and len(cases) == 1 + sum(len(v) - 1 for v in plan['factors'].values()), f'{len(cases)} cases')
    check('levels_and_seeds_of_the_ticket', all(len(v) >= 4 and plan['baseline'][k] in v for k, v in plan['factors'].items()) and len(set(plan['world']['seeds'])) >= 3 and not set(plan['world']['seeds']) & {1, 2, 3, 101, 102, 103})
    sets = [study.chosen_observers(50, plan['selection_seed'], n) for n in plan['factors']['observers']]
    check('smaller_constellations_are_inside_larger_ones', all(b < a for a, b in zip(sets, sets[1:])) and [len(s) for s in sets] == plan['factors']['observers'])
    check('conjunction_distance_waits', 'conjunction_distance_err_m' in plan['waiting'] and 'conjunction_distance_err_m' in plan['metrics']['arc_share'])


def denominators():
    """Four targets, two levels: 1 always solved, 2 seen at both levels and lost at the second, 3 not seen at the second, 4 never seen."""
    solved = lambda *ids: {str(i): dict(pos_err_m=float(i), vel_err_m_s=None, pos_3h_err_m=10.0 * i) for i in ids}  # noqa: E731
    records = {10: dict(arcs=9, revisit_min=5.0, covered=[1, 2, 3], objects=solved(1, 2, 3)), 5: dict(arcs=4, revisit_min=9.0, covered=[1, 2], objects=solved(1))}
    a, b = study.points_of('observers', [10, 5], records, {1, 2, 3, 4}, {1, 3}, ['coverage', 'orbit_success', 'pos_err_m', 'conjunction_distance_err_m'])
    check('coverage_counts_all_targets', (a['coverage'], b['coverage']) == (0.75, 0.5))
    check('success_counts_targets_seen_at_every_level', (a['orbit_success'], b['orbit_success'], b['seen_at_every_level'], b['without_orbit'], b['orbit_success_of_often_seen']) == (1.0, 0.5, 2, 1, 1.0), str(b['orbit_success']))
    check('errors_over_all_and_over_the_same_targets', a['errors']['pos_err_m']['p50'] == 2.0 and a['errors_same_targets']['pos_err_m'] == dict(n=1, p16=1.0, p50=1.0, p84=1.0))
    check('waiting_metric_is_null', a['errors']['conjunction_distance_err_m'] is None and study.over_runs([dict(p, world='w', noise_seed=1) for p in (a, b)])[0]['conjunction_distance_err_m'] is None)


def files(folder, names=('study.json', 'report.md')):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob('*')) if p.name in names or p.name == 'record.json' or p.suffix == '.svg'}


SPEC = dict(contract='bastion.designed-world-spec/1', conditions_version='test', conditions=dict(duration_s=SECONDS, eligible_min_events=3))


def write_record(world, gone=(), **changes):
    """The record that build_designed_world.py leaves in a world, with the fields the study reads."""
    made = [world / 'scenario.json', world / 'native/trajectory.bin', *sorted((world / 'measurements/ideal').glob('*.npz'))]
    record = dict(contract='bastion.designed-world/1', status='passed', seed=9, spec=SPEC, objects=[dict(instance_id=i, events=n) for i, n in zip(IDS, SIGHTINGS)],
                  outputs_sha256={p.relative_to(world).as_posix(): sha256_file(p) for p in made} | dict.fromkeys(gone, '0' * 64), wall_s=1.0, built_at='now')
    (world / 'designed-world.json').write_text(json.dumps(dict(record, **changes)), encoding='utf-8')


def programs(tmp, world, args, wanted):
    """The modules a fresh process loads for the study, against the ones whose hashes decide about continuing."""
    code = ('import json, sys; from pathlib import Path; root = Path(sys.argv[1]); sys.path.insert(0, str(root)); import tools.run_observation_study; '
            'print(json.dumps(sorted({p.relative_to(root).as_posix() for m in list(sys.modules.values()) if getattr(m, "__file__", None) for p in [Path(m.__file__).resolve()] if p.is_relative_to(root) and ".setup-cache" not in p.parts})))')
    run = subprocess.run([sys.executable, '-B', '-c', code, str(ROOT)], capture_output=True, text=True); loaded = json.loads(run.stdout) if run.returncode == 0 else [run.stderr[-300:]]
    recorded = set(json.loads((tmp / 'c/settings.json').read_text(encoding='utf-8'))['sources']); missing = sorted(set(loaded) - recorded)
    check('every_loaded_program_is_recorded', not missing and 'blocks/ideal_geometry.py' in loaded, f'{len(loaded)} loaded, {len(recorded)} recorded, missing {missing}')
    changed = lambda path: 'f' * 64 if Path(path).name == 'ideal_geometry.py' else sha256_file(path)  # noqa: E731
    with mock.patch.object(study, 'sha256_file', changed):
        code, text = call(study.main, *args, '--output', tmp / 'c')
    check('same_programs', code == 1 and 'ideal_geometry.py' in text and files(tmp / 'c') == wanted, text.strip()[-200:])


def refusals(tmp, world, other, args, wanted):
    """tmp/c is a complete run on `world`; `other` differs only in its truth."""
    def again(folder, output):
        code, text = call(study.main, '--worlds', folder, *args[2:], '--output', output)
        return code, text.strip()[-300:]
    code, text = again(other, tmp / 'c'); check('same_truth_finished_run', code == 1 and 'truth-0000.npz' in text and files(tmp / 'c') == wanted, text)
    shutil.copytree(tmp / 'c', tmp / 'half'); (tmp / 'half/study.json').unlink(); sorted((tmp / 'half/seed-9').glob('*/record.json'))[0].unlink(); left = files(tmp / 'half')
    code, text = again(other, tmp / 'half'); check('same_truth_interrupted_run', code == 1 and 'truth-0000.npz' in text and files(tmp / 'half') == left, text)
    write_record(world, bystanders=1); code, text = again(world, tmp / 'c'); check('same_world_record', code == 1 and 'designed-world.json' in text and files(tmp / 'c') == wanted, text)
    write_record(world, built_at='later', wall_s=2.0); code, text = again(world, tmp / 'c'); check('same_world_built_again_continues', code == 0 and files(tmp / 'c') == wanted, text if code else '')

    earthshine = dict(SPEC, conditions=dict(SPEC['conditions'], earthshine=False))
    for name, changes, word in (('another_spec', dict(spec=earthshine), 'different: conditions'), ('a_failed_world', dict(status='failed'), 'failed'), ('files_that_are_not_of_the_record', dict(outputs_sha256={}), 'truth-0000.npz'),
                                ('a_world_that_lost_files', dict(gone=['measurements/ideal/l1-0001.npz', 'measurements/ideal/truth-0001.npz']), 'l1-0001.npz')):
        write_record(world, **changes); code, text = again(world, tmp / 'x'); check(f'refuses_{name}', code == 1 and word in text and not (tmp / 'x').exists(), text)
        if (tmp / 'x').exists():
            shutil.rmtree(tmp / 'x')
    (world / 'designed-world.json').unlink(); code, text = again(world, tmp / 'x'); check('refuses_a_world_without_a_record', code == 1 and 'designed-world.json' in text and not (tmp / 'x').exists(), text)
    write_record(world)


def main():
    plan = json.loads(study.PLAN.read_text(encoding='utf-8')); design(plan); denominators()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); world = tmp / 'world'; make_world(world); write_record(world); (tmp / 'spec.json').write_text(json.dumps(SPEC, indent=1), encoding='utf-8'); count = sum(SIGHTINGS)
        small = copy.deepcopy(plan); small['world'] = dict(plan['world'], spec=str(tmp / 'spec.json'), seeds=[9], window_s=[0, SECONDS]); small.update(noise_seeds=[42], baseline=dict(observers=count, arc_share=1.0, noise_arcsec=10)); small['factors'] = dict(observers=[count, 5], arc_share=[1.0, 0.6], noise_arcsec=[10, 40])
        (tmp / 'plan.json').write_text(json.dumps(small), encoding='utf-8'); args = ['--worlds', world, '--plan', tmp / 'plan.json', '--workers', 1]
        code, text = call(study.main, *args, '--output', tmp / 'a'); check('study_runs', code == 0, text[-600:] if code else '')
        if code:
            return
        made = json.loads((tmp / 'a/study.json').read_text(encoding='utf-8')); first = {f: made['factors'][f]['points'][0] for f in study.FACTORS}
        check('finds_the_objects_at_the_baseline', all(p['coverage'] == 1.0 for p in first.values()) and all(first[f]['errors']['pos_err_m']['n'] == SIGHTINGS.count(3) for f in ('arc_share', 'noise_arcsec')), str({f: (p['coverage'], p['orbits'], p['seen_at_every_level']) for f, p in first.items()}))
        check('fewer_arcs_when_asked', all(b['arcs'] < a['arcs'] for f in ('observers', 'arc_share') for a, b in [made['factors'][f]['points']]) and len({p['arcs'] for p in made['factors']['noise_arcsec']['points']}) == 1)

        base = tmp / 'a/seed-9'; tracks = data.read_tracks(base / 'tracks-10-42.bin'); cameras = sorted(study.chosen_observers(count, small['selection_seed'], 5)); where = '--measurements', world / 'measurements/ideal', '--scenario', world / 'scenario.json', '--trajectory', world / 'native/trajectory.bin'
        code, text = call(run_od.main, *where, '--noise-arcsec', 10, '--seed', 42, '--to-hour', SECONDS / 3600, '--observers', *cameras, '--tracks-only', '--workers', 1, '--output', tmp / 'less'); less = data.read_tracks(tmp / 'less/tracks.bin')
        positions = study.kept(tracks[0], (5, 1.0, 10), small, count, 10.0)
        same = [np.array_equal(getattr(tracks[0][k], n), getattr(x, n)) for k, x in zip(positions, less[0]) for n in ('observer', 't_start', 't_end', 't', 'u', 'sigma', 'pos', 'vel')] + [np.array_equal(getattr(tracks[1][k], n), getattr(x, n)) for k, x in zip(positions, less[1]) for n in ('states', 'covs', 'chi2')]
        check('same_as_less', code == 0 and len(positions) == len(less[0]) > 0 and all(same), f'{len(positions)} arcs of cameras {cameras}')
        nested = [set(study.kept(tracks[0], (count, s, 10), small, count, 10.0)) for s in (1.0, 0.8, 0.6, 0.4)]; check('fewer_arcs_are_inside_more', len(nested[0]) == len(tracks[0]) and all(b <= a for a, b in zip(nested, nested[1:])), str([len(x) for x in nested]))

        z = [ideal.read_measurements(world / 'measurements/ideal', 0, SECONDS * 10, 10.0, n, 42) for n in (0, 5, 20)]; move = [np.linalg.norm(x.u - z[0].u, axis=1) for x in z[1:]]
        check('noise_only_moves_directions', all(np.array_equal(x.t, z[0].t) and np.array_equal(x.observer, z[0].observer) for x in z) and np.allclose(move[1], 4 * move[0], rtol=1e-6) and 0.8 < np.sqrt((move[0]**2).mean() / 2) / (5 * orbit.ARCSEC) < 1.2)

        code, text = call(study.main, '--worlds', world, '--workers', 1, '--output', tmp / 's', '--smoke', 2); s = json.loads((tmp / 's/study.json').read_text(encoding='utf-8')) if code == 0 else {}
        check('smoke_run_says_what_it_is', code == 0 and s['smoke'] == 2 and '冒煙' in text and s['factors']['observers']['points'][0]['targets'] == 2, text[-300:] if code else '')

        # other names in the truth files: the catalogues stay, only the scores may change
        other = tmp / 'renamed'; shutil.copytree(world, other); path = other / 'measurements/ideal/truth-0000.npz'
        with np.load(path) as t:
            truth = {k: t[k] for k in t.files}
        truth['instance_id'] = np.array([{a: b for a, b in zip(IDS, IDS[1:] + IDS[:1])}[i] for i in truth['instance_id'].tolist()]); np.savez(path, **truth); write_record(other, objects=[dict(instance_id=b, events=n) for b, n in zip(IDS[1:] + IDS[:1], SIGHTINGS)])
        code, _ = call(study.main, '--worlds', other, '--plan', tmp / 'plan.json', '--workers', 1, '--output', tmp / 'b'); orbits = lambda x: {p.parent.name: json.loads(p.read_text(encoding='utf-8'))['orbits'] for p in sorted((x / 'seed-9').glob('*/catalogue.json'))}  # noqa: E731
        check('no_truth', code == 0 and orbits(tmp / 'a') == orbits(tmp / 'b') and len(orbits(tmp / 'a')) == 4 and files(tmp / 'a') != files(tmp / 'b'))

        code, _ = call(study.main, *args, '--output', tmp / 'c'); wanted = files(tmp / 'a'); check('repeat_gives_the_same_bytes', code == 0 and files(tmp / 'c') == wanted and len(wanted) > 8, f'{len(wanted)} files')
        gone = sorted((tmp / 'c/seed-9').glob('*/record.json'))[0]; gone.unlink(); (tmp / 'c/study.json').unlink(); (tmp / 'c/seed-9/tracks-40-42.bin').unlink(); code, _ = call(study.main, *args, '--output', tmp / 'c'); check('continues_with_the_same_bytes', code == 0 and files(tmp / 'c') == wanted)
        programs(tmp, world, args, wanted); refusals(tmp, world, other, args, wanted)
        small['noise_seeds'] = [43]; (tmp / 'plan.json').write_text(json.dumps(small), encoding='utf-8'); code, text = call(study.main, *args, '--output', tmp / 'c'); check('refuses_another_plan', code == 1 and 'plan' in text and files(tmp / 'c') == wanted, text.strip()[-100:])
        code, text = call(study.main, '--worlds', world, '--output', tmp / 'd'); check('refuses_worlds_that_are_not_in_the_plan', code == 1 and not (tmp / 'd').exists(), text.strip()[-100:])
        scenario = json.loads((world / 'scenario.json').read_text(encoding='utf-8')); (world / 'scenario.json').write_text(json.dumps(dict(scenario, seed=101)), encoding='utf-8'); code, text = call(study.main, '--worlds', world, '--output', tmp / 'd', '--smoke', 2); check('refuses_acceptance_worlds', code not in (0, None) and not (tmp / 'd').exists(), str(code))


if __name__ == '__main__':
    main()
    print(f'{"FAILED: " + ", ".join(FAILED) if FAILED else "ALL PASSED"}')
    raise SystemExit(bool(FAILED))
