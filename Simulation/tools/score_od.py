"""Score a catalogue of run_od.py against the truth (acceptance table in 07 section 3).

    python Simulation/tools/score_od.py --run <run_od output> --truth <run>/ideal --scenario <scenario.json> --trajectory <trajectory.bin>

Limits and targets: Simulation/contracts/od-scoring-default.json, or --config. Writes <run>/score.json, or --output.
Exit code 0 means scored, not passed; `targets_met` holds the verdicts.
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from od import data, scoring

from adapter.provenance import git_state, sha256_file

DEFAULT_CONFIG = ROOT / 'contracts' / 'od-scoring-default.json'


def report(s):
    def show(x, percent=True):
        return 'none' if x is None else f'{100 * x:.1f}%' if percent else f'{x:.3g}'
    met = {name: 'met' if ok else 'NOT MET' for name, ok in s['targets_met'].items()}
    yield f'eligible objects   {s["eligible"]:<10} {met["eligible"]}'
    yield f'found              {s["found"]}/{s["eligible"]} = {show(s["found_rate"])}   {met["found_rate"]}'
    yield f'pair precision     {show(s["pair_precision"]):<10} {met["pair_precision"]}'
    across = s['pairs'].get('across_camera_kinds')
    if across:
        yield f'across camera kinds    precision {show(across["precision"])} of {across["grouped"]} joined pairs'
    for kind, x in s['pairs'].items():
        yield f'missed pairs       {x["missed"]} of {x["total"]} ({"across camera kinds, eligible" if kind == "across_camera_kinds" else kind} objects)'
    yield f'orbit pass rate    {show(s["orbit_pass"]):<10} {met["orbit_pass"]}'
    yield f'median position error  {show(s["error_median"].get("pos_err_m"), False)} m'
    yield f'per parameter      {met["parameter_pass"]}   (limits: {s["limits_status"]})'
    for name, limit in s['limits'].items():
        yield (f'  {name:<16} pass {show(s["parameter_pass"][name]):<7} limit {limit:<8g} '
               f'median {show(s["error_median"][name], False):<9} p85 {show(s["error_p85"][name], False)}')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--run', type=Path, required=True)
    ap.add_argument('--truth', type=Path, required=True, help='folder with l1-*.npz and truth-*.npz')
    ap.add_argument('--scenario', type=Path, required=True)
    ap.add_argument('--trajectory', type=Path, required=True)
    ap.add_argument('--config', type=Path, default=DEFAULT_CONFIG)
    ap.add_argument('--output', type=Path)
    ap.add_argument('--release', type=Path, help='release record of the lab job; only for sealed seeds')
    a = ap.parse_args(argv)
    from tools.release import check_world        # decides only whether to start, so it is not among the recorded programs
    check_world(a.scenario, a.release)
    try:
        catalogue = data.read_catalogue(a.run / 'catalogue.json')
        scoring.check_inputs(catalogue, a.run, a.truth, a.scenario)
        truth, config = scoring.Truth(a.truth, a.scenario, a.trajectory), json.loads(a.config.read_text(encoding='utf-8'))
        scoring.check_world_record(truth, a.truth, catalogue['provenance']['settings']['window_s'], config['min_sightings'])
        result = scoring.score(catalogue, data.read_tracks(a.run / 'tracks.bin')[0], truth, config)
    except (ValueError, OSError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    inputs = [dict(file=p.name, bytes=p.stat().st_size, sha256=sha256_file(p))
              for p in (a.run / 'catalogue.json', a.run / 'tracks.bin', *sorted(a.truth.glob('truth-*.npz')), a.config)]
    provenance = dict(**git_state(ROOT.parent), seed=catalogue['provenance']['seed'], inputs=inputs)
    (a.output or a.run / 'score.json').write_text(json.dumps(dict(schema=scoring.SCHEMA, provenance=provenance, **result), indent=1, allow_nan=False),
                                                  encoding='utf-8')
    print('\n'.join(report(result)))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
