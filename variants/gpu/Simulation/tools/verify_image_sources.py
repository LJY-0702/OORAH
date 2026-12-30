"""One check for everything that can make images for the image chain (02 section 5, image source): the CPU scene, the graphics card, later an engine.

A source is a function (scene, observers, frames) -> electrons before noise [image, row, column], linear, 64-bit. What it must show comes from the ideal
measurements of the world (blocks/ideal_geometry.py) and from the magnitudes, not from another source: position, light, streak, stars, empty sky.
Then sources with usual faults of a game engine are given to the same check, and each must be refused.

    python Simulation/tools/verify_image_sources.py [--only cpu]        # synthetic, about a minute; card: needs what od/gpu.py names
"""
import argparse
import math
from pathlib import Path
import sys
import tempfile

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import sensor_model, sensor_scene  # noqa: E402
from tools import verify_image_chain as small  # noqa: E402

POSITION, LIGHT, SHAPE = 0.005, 0.002, 0.02      # px; share of the light; px^2 of the second moment. M1 is good to about 0.1 px, so the images may not add to it
WINDOW = 12                                      # px around a target
FAILED = []


def cpu(scene, observers, frames):
    return np.stack([scene.light(int(o), int(f))[0] for o, f in zip(observers, frames)])


def card(scene, observers, frames):
    from adapter import sensor_gpu
    return sensor_gpu.SensorBatch(scene).light(observers, frames)[0].get()


SOURCES = dict(cpu=cpu, card=card)               # an engine is one more line


# faults of engines, on top of the reference
def tone_mapped(*a):
    x = cpu(*a); white = 2e4
    return x / (1 + x / white)


def eight_bit(*a):
    x = cpu(*a); top = max(x.max(), 1)
    return np.rint(x / top * 255) / 255 * top


def temporal_anti_aliasing(scene, o, f):
    return 0.9 * cpu(scene, o, f) + 0.1 * cpu(scene, o, np.asarray(f) - 1)


def half_a_pixel(*a):
    x = cpu(*a)
    return 0.5 * (x + np.roll(x, 1, axis=2))


def single_precision(scene, o, f):
    """Positions as 32-bit numbers in metres from the centre of the Earth."""
    sample = scene.reader.sample
    scene.reader.sample = lambda *a: tuple(x.astype(np.float32).astype(np.float64) for x in sample(*a))
    try:
        return cpu(scene, o, f)
    finally:
        del scene.reader.sample


FAULTS = dict(tone_mapping=tone_mapped, eight_bit=eight_bit, temporal_anti_aliasing=temporal_anti_aliasing, half_a_pixel_off=half_a_pixel)


class World:
    def __init__(self, folder, exposure):
        small.make_world(folder); self.scenario = sensor_scene.json.loads((folder / 'scenario.json').read_text(encoding='utf-8')); self.folder, self.exposure = folder, exposure
        ideal = folder / 'measurements/ideal'
        with np.load(ideal / 'l1-0000.npz') as z, np.load(ideal / 'truth-0000.npz') as t:
            a = {k: z[k] for k in ('frame', 'observer', 'u_px', 'v_px')} | {k: t[k] for k in ('instance_id', 'apparent_mag')}
        at = {(int(o), int(i), int(f)): k for k, (o, i, f) in enumerate(zip(a['observer'], a['instance_id'], a['frame']))}; rng = np.random.default_rng(8); self.rows = []
        w, h, fps = small.WIDTH, small.HEIGHT, small.FPS; several = {}
        for o, f in zip(a['observer'].tolist(), a['frame'].tolist()):
            several[o, f] = several.get((o, f), 0) + 1
        for k in rng.permutation(len(a['frame'])):      # alone in its image, away from the border, seen in the images before and after
            o, i, f, u, v = int(a['observer'][k]), int(a['instance_id'][k]), int(a['frame'][k]), a['u_px'][k], a['v_px'][k]; before, after = at.get((o, i, f - 1)), at.get((o, i, f + 1))
            if several[o, f] > 1 or before is None or after is None or not (WINDOW + 3 < u < w - WINDOW - 3 and WINDOW + 3 < v < h - WINDOW - 3):
                continue
            speed = [(a[c][after] - a[c][before]) * fps / 2 * exposure for c in ('u_px', 'v_px')]
            if math.hypot(*speed) < 6:
                self.rows.append((o, f, u, v, float(a['apparent_mag'][k]), *speed))
            if len(self.rows) == 40:
                break
        self.rows = np.array(self.rows)

    def scene(self, stars=np.zeros((0, 3)), vmag=np.zeros(0)):
        s = sensor_scene.SensorScene(self.scenario, self.folder / 'native/trajectory.bin', dict(settings=sensor_model.settings(dict(mesh_calibration=None)), mesh_sphere_albedo={}), stars, vmag)
        s.half = self.exposure / 2
        return s


def moments(image, u, v):
    """Light, centre and second moments of a source on an empty sky."""
    x, y = int(u) - WINDOW, int(v) - WINDOW; part = image[y:y + 2 * WINDOW + 1, x:x + 2 * WINDOW + 1]; px, py = np.arange(part.shape[1]) + x + 0.5, np.arange(part.shape[0]) + y + 0.5       # the centre of the first pixel is (0.5, 0.5)
    total = part.sum(); cu, cv = (part.sum(0) @ px) / total, (part.sum(1) @ py) / total
    return total, cu, cv, (part.sum(0) @ (px - cu)**2) / total, (part.sum(1) @ (py - cv)**2) / total


def judge(source, world):
    """What is wrong with a source: {} when it can be used for measurements."""
    rows, wrong = world.rows, {}; who, when = rows[:, 0].astype(int), rows[:, 1].astype(int); scene = world.scene(); q = scene.sensor; image = np.asarray(source(scene, who, when))
    if image.shape != (len(rows), q.height, q.width) or image.dtype != np.float64 or not np.isfinite(image).all() or image.min() < 0:
        return dict(form=f'{image.shape} {image.dtype}')
    got = np.array([moments(i, u, v) for i, (_, _, u, v, *_) in zip(image, rows)]); want = q.electrons(rows[:, 4]); size = q.sigma**2 + 1 / 12      # of the blur, and of the pixel
    found = dict(position=np.hypot(got[:, 1] - rows[:, 2], got[:, 2] - rows[:, 3]).max(), light=np.abs(got[:, 0] / want - 1).max(), streak=np.abs(got[:, 3:] - size - rows[:, 5:]**2 / 12).max())
    for name, limit in dict(position=POSITION, light=LIGHT, streak=SHAPE).items():
        if not found[name] < limit:
            wrong[name] = float(found[name])
    empty = image.sum((1, 2)) - got[:, 0]
    if np.abs(empty / want).max() > LIGHT:       # no light besides the target
        wrong['empty_sky'] = float(np.abs(empty / want).max())
    scene.reader.close()
    # stars: one image of every camera, stars of known brightness far from each other and from the target
    _, one = np.unique(who, return_index=True); g = scene.geo; t = when[one] / small.FPS; r, _ = g.cams.pose(t, who[one]); rng = np.random.default_rng(5); lay = []
    for k in range(len(one)):
        for x in range(30, q.width - 30, 50):
            for y in range(30, q.height - 30, 50):
                at = np.array([x, y]) + rng.uniform(-0.5, 0.5, 2); d = np.r_[(at - [q.width / 2, q.height / 2]) / q.f, 1.0]
                if math.hypot(*(at - rows[one[k], 2:4])) > 3 * WINDOW:
                    lay.append((k, *at, *(r[k] @ (d / np.linalg.norm(d)))))
    lay = np.array(lay); k = lay[:, 0].astype(int); vmag = rng.uniform(4, 10, len(lay)); scene = world.scene(lay[:, 3:], vmag); image = np.asarray(source(scene, who[one], when[one]))
    clear = np.zeros(len(lay), bool)
    for j in range(len(one)):
        states = scene.reader.sample(np.full(scene.count, t[j]), np.arange(scene.count))[0]; clear[k == j] = ~sensor_scene.blocked(states[g.N + who[one[j]]], lay[k == j, 3:], states[g.sun + 1], infinite=True)
    alone = [i for i in np.flatnonzero(clear) if not any(j != i and np.abs(lay[j, 3:] - lay[i, 3:]).max() < 3 * WINDOW / q.f for j in range(len(lay)))]      # a star of another camera may be near
    got = np.array([moments(image[k[i]], lay[i, 1], lay[i, 2]) for i in alone]); want = q.electrons(vmag)[alone]; at = lay[alone, 1:3]; clear = alone
    for name, x, limit in (('star_position', np.hypot(*(got[:, 1:3] - at).T).max(), POSITION), ('star_light', np.abs(got[:, 0] / want - 1).max(), LIGHT)):
        if not (len(clear) > 20 and x < limit):
            wrong[name] = float(x)
    scene.reader.close(); judge.told = f'{len(rows)} targets, {len(clear)} stars; largest errors: position {found["position"]:.2g} px, light {found["light"]:.2g}, streak {found["streak"]:.2g} px^2, star {np.hypot(*(got[:, 1:3] - at).T).max():.2g} px and {np.abs(got[:, 0] / want - 1).max():.2g}'
    return wrong


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); ap.add_argument('--only', nargs='+', choices=SOURCES, default=list(SOURCES)); a = ap.parse_args()

    def check(name, ok, detail):
        print(f'{"PASS" if ok else "FAIL"} {name}: {detail}', flush=True)
        if not ok:
            FAILED.append(name)
    with tempfile.TemporaryDirectory() as tmp:
        worlds = dict(still=World(Path(tmp) / 'still', 0.01), moving=World(Path(tmp) / 'moving', 0.5))
        for name in a.only:
            for what, world in worlds.items():
                wrong = judge(SOURCES[name], world); check(f'{name}, {what}', not wrong and len(world.rows) > 20, f'{getattr(judge, "told", "")} {wrong or ""}')
        for name, source in FAULTS.items():
            wrong = judge(source, worlds['still']); check(f'refused: {name}', bool(wrong), str(wrong))
        wrong = judge(single_precision, worlds['still']); print(f'INFO positions in single precision (steps of 0.5 m), targets 300 to 2,000 km away: {judge.told}; {"refused " + str(wrong) if wrong else "not refused here: the error grows as the distance shrinks"}')
    print('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS image sources'); return 1 if FAILED else 0


if __name__ == '__main__':
    raise SystemExit(main())
