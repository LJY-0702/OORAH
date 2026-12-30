"""An existing world seen by other cameras: same satellites, objects, orbits and times (V2-15).

    python Simulation/tools/change_cameras.py --world <world> --cameras star_tracker star_tracker_new wide --output <new folder>

Satellite k gets the camera k modulo the number of names, so one name gives the world with that camera alone. Where the camera
points stays as it was. Writes scenario.json, native/trajectory.bin (a copy) and measurements/ (the ideal layer, about as long as
for the world itself). Names: Simulation/contracts/camera-profiles. A designed world keeps its objects but not its list of eligible
ones, which holds for its own camera only: the scorer counts them again.
"""
import argparse
import copy
import json
import os
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder

FIELDS = ('width', 'height', 'horizontal_fov_deg', 'profile', 'exposure_s', 'aperture_m')
OPTIONAL = ('limiting_mag', 'sun_exclusion_deg')


def change(scenario, profiles):
    """A copy of the scenario in which observer k has the camera profiles[k modulo their number]."""
    out = copy.deepcopy(scenario)
    out.pop('fps', None)
    equal = len({p['profile'] for p in profiles}) == 1
    for k, observer in enumerate(out['observers']):
        p, camera = profiles[k % len(profiles)], observer['camera']
        for key in (*FIELDS, *OPTIONAL, 'fps'):
            camera.pop(key, None)
        camera.update({key: p[key] for key in FIELDS}, **{key: p[key] for key in OPTIONAL if key in p})
        if not equal:
            camera['fps'] = p['fps']
    if equal:
        out['fps'] = profiles[0]['fps']
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--world', type=Path, required=True, help='folder with scenario.json and native/trajectory.bin')
    ap.add_argument('--cameras', nargs='+', required=True, metavar='PROFILE')
    ap.add_argument('--duration', type=float, help='s; default: the whole trajectory')
    ap.add_argument('--output', type=Path, required=True, help='must not exist')
    a = ap.parse_args(argv)
    if a.output.exists():
        ap.error(f'{a.output} exists; choose a new folder')
    folder = ROOT / 'contracts' / 'camera-profiles'
    for name in a.cameras:
        if not (folder / f'{name}.json').is_file():
            ap.error(f'no camera profile {name}')
    from tools.run_ideal_measurements import run
    scenario = change(json.loads((a.world / 'scenario.json').read_text(encoding='utf-8')),
                      [json.loads((folder / f'{name}.json').read_text(encoding='utf-8')) for name in a.cameras])
    for where, key in [(x, 'manifest') for x in scenario.get('model_packages', [])] + [(scenario.get('environment', {}), k) for k in list(scenario.get('environment', {}))]:
        if isinstance(where[key], str) and (a.world / where[key]).is_file():
            where[key] = os.path.relpath((a.world / where[key]).resolve(), a.output.resolve()).replace('\\', '/')
    (a.output / 'native').mkdir(parents=True)
    (a.output / 'scenario.json').write_text(json.dumps(scenario, indent=2) + '\n', encoding='utf-8')
    shutil.copyfile(a.world / 'native' / 'trajectory.bin', a.output / 'native' / 'trajectory.bin')
    manifest = run(a.output / 'scenario.json', a.output / 'native' / 'trajectory.bin', a.output / 'measurements', a.duration)
    print(f'{a.output}: {len(scenario["observers"])} cameras of {len(set(a.cameras))} kinds, {manifest["l1_rows"]} measurements')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
