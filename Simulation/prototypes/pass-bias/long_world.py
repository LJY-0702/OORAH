"""THROW-AWAY prototype (V3-P2, E5): a longer copy of a development world, for more passes per object.

    python -B long_world.py <world> <new folder> <hours> <take every n-th object>
Objects: every n-th of those with at least 3 passes in the first two hours. Two-body motion from the states of the world at t = 0 (its truth is a point mass as well).
Images per second as in the world. (One per second was tried first: M2's thinning then cuts the corners of bent tracks, and only 67 % of the truths were inside the 95 % region.)
"""
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import numpy as np  # noqa: E402
from blocks.ideal_geometry import IdealGeometry, visible  # noqa: E402
from blocks.trajectory_reader import TrajectoryReader, write_trajectory  # noqa: E402
from od import orbit, scoring  # noqa: E402
from tools.build_designed_world import MemoryTrajectory  # noqa: E402

STEP = 10.


def piece(job):
    folder, first, end = job; scenario = json.loads((folder/'scenario.json').read_text(encoding='utf-8')); geometry = IdealGeometry(scenario, TrajectoryReader(folder/'native/trajectory.bin')); out = []
    for t0 in range(first, end, 60):
        with np.errstate(divide='ignore', invalid='ignore'):
            z = geometry.evaluate(t0, 60, scenario['duration_s']*scenario['fps'])
        if z is not None:
            k = visible(z, geometry.cams); out.append([z[n][k] for n in ('frame', 'observer', 'ra_rad', 'dec_rad', 'instance_id', 'apparent_mag')])
    return [np.concatenate(x) for x in zip(*out)]


def main(world, folder, hours, every):
    clock = time.time(); world, folder, seconds = Path(world), Path(folder), round(float(hours)*3600); scenario = json.loads((world/'scenario.json').read_text(encoding='utf-8')); N = len(scenario['objects'])
    truth = scoring.Truth(world/'measurements/ideal', world/'scenario.json', world/'native/trajectory.bin'); ids = sorted(common.eligible(truth, 7200))[::int(every)]
    reader = TrajectoryReader(world/'native/trajectory.bin'); first = np.array(reader.states[0]); reader.close(); keep = [truth.index[i] for i in ids]; first = first[keep + list(range(N, len(first)))]
    knots = np.arange(0, seconds + scoring.PREDICTION_S + 2*STEP, STEP); states = np.empty((len(knots), len(first), 6))
    for e, s in enumerate(first[:-2]):
        r, v, _ = orbit.propagate(np.repeat(s[None, :3], len(knots), 0), np.repeat(s[None, 3:], len(knots), 0), knots); states[:, e] = np.c_[r, v]
    states[:, -2:, :3] = first[-2:, :3] + knots[:, None, None]*first[-2:, 3:]; states[:, -2:, 3:] = first[-2:, 3:]      # Sun and Moon: straight on, as calibration.py
    scenario.update(objects=[scenario['objects'][k] for k in keep], duration_s=seconds, scenario_id=f'{scenario["scenario_id"]}-{hours}h-every-{every}')
    (folder/'native').mkdir(parents=True); (folder/'measurements/ideal').mkdir(parents=True); (folder/'scenario.json').write_text(json.dumps(scenario), encoding='utf-8'); write_trajectory(folder/'native/trajectory.bin', states, STEP, (len(knots) - 1)*STEP)
    with ProcessPoolExecutor(4) as pool:
        frame, observer, ra, dec, who, mag = map(np.concatenate, zip(*pool.map(piece, [(folder, a, min(a + 900, seconds)) for a in range(0, seconds, 900)])))
    n = np.arange(len(frame)); np.savez(folder/'measurements/ideal/l1-0000.npz', measurement_id=n, frame=frame, observer=observer, ra_rad=ra, dec_rad=dec); np.savez(folder/'measurements/ideal/truth-0000.npz', measurement_id=n, instance_id=who, apparent_mag=mag)
    a, b = truth, scoring.Truth(folder/'measurements/ideal', folder/'scenario.json', folder/'native/trajectory.bin'); print(f'{len(ids)} objects, {len(n)} sightings, {time.time() - clock:.0f} s')
    for h in range(2, round(float(hours)) + 1, 2):
        c = b.sightings(0, np.rint(h*3600*b.rates)); print(f'first {h} h: passes per object median {np.median([c[i] for i in ids]):.0f}, all {sum(c.values())}', end='')
        print(f'; the world itself: {sum(a.sightings(0, np.rint(7200*a.rates))[i] for i in ids)}' if h == 2 else '')


if __name__ == '__main__':
    main(*sys.argv[1:])
