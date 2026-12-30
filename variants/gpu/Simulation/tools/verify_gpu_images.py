"""Images and M1 on the graphics card (adapter/sensor_gpu.py, od/m1_gpu.py) against the CPU programs, which stay the reference (#49).

light           without noise both give the same counts in every pixel, and the same record of every target
faint           sources at the limit of M1 are found equally often with the noise of numpy and of the card
noise           counts of an even light follow the exact distribution (Poisson + normal, rounded, clipped): chi-square over all counts, mean,
                variance, tails; neighbours, images and cameras are independent; an image does not depend on the batch it is made in
spots           M1 on the same images: same spots within the limits of verify_m1_native.py, also on random cameras and images full of a body
blocks          the part files do not depend on what the same program made before, on the cuts, or on holes in the plan
chain           run_image_chain.py with and without --gpu on a small world: equal without noise
Synthetic only. Needs an NVIDIA card and the packages named in od/gpu.py; without them it fails and says so.
"""
import argparse
import json
import math
from pathlib import Path
import sys
import tempfile
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import sensor_gpu, sensor_model, sensor_scene  # noqa: E402
from od import gpu, m1_gpu, star_removal as sr  # noqa: E402
from tools import run_image_chain as chain, verify_image_chain as small, verify_m1_native as same  # noqa: E402
from tools.verify_star_removal import FAILED, check  # noqa: E402

LEAST_P = 1e-6          # a right generator fails one of about 30 tests at this level once in 30,000 runs; the numbers are fixed, so it does not vary


class Memory:
    """An empty stand-in for SkyMemory that lets the card search one image at a time, with the images SkyMemory would hold."""

    def __init__(self, o):
        self.o, self.kept, self.finder = o, [], None

    def add(self, image, r, t, bodies=None):
        if self.kept and t < self.kept[-1][0]:
            self.kept = []
        if self.kept and t - self.kept[-1][0] < sr.STEP_S*(1 - 1e-6):
            return
        look = m1_gpu.Finder(self.o, image.shape, np.zeros((0, 3)), np.zeros(0), 1); look.room(1)[0] = gpu.cupy().asarray(image); look.search([0], [t], r[None], [bodies], [None])
        if look.samples[m1_gpu.KEPT] >= 1000:
            self.kept = [*self.kept, (t, image.copy(), np.array(r), bodies)][-sr.FRAMES:]


def by_both(image, r, t, o, stars, flux, memory, bodies=None):
    if memory.finder is None or memory.told is not stars:
        memory.finder, memory.told = m1_gpu.Finder(o, image.shape, stars, flux, sr.FRAMES + 1), stars
    every = [*memory.kept, (t, image, r, bodies)]; names = list(range(len(every))); room = memory.finder.room(len(every)); memory.finder.forget()
    room[:] = gpu.cupy().asarray(np.stack([x[1] for x in every]))
    s = memory.finder.search(names, [x[0] for x in every], np.stack([x[2] for x in every]), [x[3] for x in every], [None]*len(memory.kept) + [names[:-1]])
    return m1_gpu.one_image(s, names[-1])


def scene_of(folder, **settings):
    """Camera and world of verify_image_chain.py."""
    small.make_world(folder); scenario = json.loads((folder/'scenario.json').read_text(encoding='utf-8'))
    with np.load(folder/'stars.npz') as z:
        stars, vmag = z['direction'], z['vmag']
    return sensor_scene.SensorScene(scenario, folder/'native/trajectory.bin', dict(settings=sensor_model.settings(dict(mesh_calibration=None, **settings)), mesh_sphere_albedo={}), stars, vmag)


def light():
    """Random moments of all cameras, and the moments with a target. Large targets, so that some have a shape and some move."""
    with tempfile.TemporaryDirectory() as tmp:
        world = Path(tmp)/'world'; scene = scene_of(world, noise=False); wrong, targets, shapes, worst = [], 0, 0, 0.0; q = scene.sensor; g = scene.geo; g.size_m = g.size_m*[1, 20, 60]; g.albedo = g.albedo/[1, 400, 3600]; rng = np.random.default_rng(6)
        with np.load(world/'measurements/ideal/l1-0000.npz') as z:
            pick = rng.choice(len(z['frame']), 60, replace=False); who, when = z['observer'][pick].astype(int), z['frame'][pick].astype(int)
        who, when = np.r_[who, rng.integers(0, 8, 60)], np.r_[when, rng.integers(1, small.SECONDS*small.FPS, 60)]
        for exposure in (0.01, 0.2, 1.5):       # still, short and long streaks
            scene.half = exposure/2; card = sensor_gpu.SensorBatch(scene); image, seen = card.light(who, when); counts = card.counts(image, who, when).get(); image = image.get()
            for i in range(len(who)):
                a, records = scene.light(int(who[i]), int(when[i])); records = [t for t in records if 0 <= t['u'] < q.width and 0 <= t['v'] < q.height]; mine = seen['image'] == i; worst = max(worst, float(np.abs(a - image[i]).max()/max(a.max(), 1)))
                want = np.array([[t[k] if t[k] is not None else np.nan for k in ('instance_id', 'u', 'v', 'mag', 'electrons', 'streak_px', 'diameter_px')] for t in records]).reshape(-1, 7); have = np.column_stack([seen[k][mine] for k in ('instance_id', 'u', 'v', 'mag', 'electrons', 'streak_px', 'diameter_px')])
                targets += len(want); shapes += int((want[:, 6] > 0.1).sum()); pixels = int((q.counts(q.expose(a, (0,))) != counts[i]).sum())
                if pixels or want.shape != have.shape or not np.allclose(want, have, rtol=1e-9, atol=1e-7, equal_nan=True):
                    wrong.append((exposure, int(who[i]), int(when[i]), pixels))
        scene.reader.close(); return not wrong and targets > 100 and shapes > 10, f'{3*len(who)} images, {targets} targets ({shapes} with a shape), largest error {worst:.1g} of the brightest pixel; other: {wrong[:3]}'


def blocks():
    """The files do not depend on what was made before them: all blocks in one turn, each alone in a new or a used program, backwards, and with holes in the plan."""
    from tools import image_spots, image_spots_gpu
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); world = tmp/'world'; small.make_world(world); scenario = json.loads((world/'scenario.json').read_text(encoding='utf-8')); every, start = 5, 10; kept = dict(image_spots._WORK); image_spots._WORK.clear()
        with np.load(world/'stars.npz') as z:
            stars, vmag = z['direction'], z['vmag']
        sensors = {'noisy': sensor_model.settings(dict(sensor_model.profile_settings(scenario['observers'][0]['camera']), mesh_calibration=None))}; image_spots.setup(world, scenario, stars, vmag, sensors, dict(method='both', catalogue_error=[0.2, 0.2]), start, every)
        plan = np.array([(o, f, 0) for o in (0, 1, 2) for f in range(start, start + 121*every, every)]); parts = np.split(plan, [1, 40, 121, 130, 250]); wrong = []; total = 0

        def made(maker, jobs, name):
            jobs = [(tmp/f'{name}-{i}.npz', x) for i, x in jobs]; assert sum(maker.blocks(jobs)) == len(jobs); return {p.stem.split('-')[-1]: dict(np.load(p)) for p, _ in jobs}

        def differ(name, a, b):
            wrong.extend(f'{name} {i} {k}' for i in b for k in b[i] if not np.array_equal(a[i][k], b[i][k], equal_nan=True))
        jobs = list(enumerate(parts)); used = image_spots_gpu.Maker(); whole = made(used, jobs, 'whole'); total = sum(len(x['spots_noisy']) + len(x['fixed_noisy']) for x in whole.values())
        for job in reversed(jobs):
            differ('used', whole, made(used, [job], 'used')); differ('new', whole, made(image_spots_gpu.Maker(), [job], 'new'))
        holes = [(i, x[np.random.default_rng(i).random(len(x)) < 0.6]) for i, x in jobs]; holes = [(i, x) for i, x in holes if len(x)]; got = made(used, holes, 'holes')
        for i, x in holes:
            for k in ('spots_noisy', 'fixed_noisy', 'images'):
                a, b = whole[str(i)][k], got[str(i)][k]; key = lambda y: y[:, 0]*1e6 + y[:, 1]  # noqa: E731
                if not np.array_equal(a[np.isin(key(a), key(x))], b):
                    wrong.append(f'holes {i} {k}')
        for s in image_spots._WORK['scenes'].values():
            s.reader.close()
        image_spots._WORK.clear(); image_spots._WORK.update(kept); return not wrong and total > 50, f'{len(plan)} images in {len(parts)} blocks, {total} spots and fixed lights; other: {wrong[:5]}'


def count_chances(mean, q, top):
    """Exact chance of every count for an expected number of electrons (sky included)."""
    n = np.arange(max(0, int(mean - 12*math.sqrt(mean) - 30)), int(mean + 14*math.sqrt(mean) + 60)); p = np.array([math.exp(k*math.log(mean) - mean - math.lgamma(k + 1)) for k in n]); edge = (np.arange(top + 2) - 0.5 - q.settings['pedestal_counts'])*q.gain
    x = (edge[:, None] - n)/q.read_e; below = 0.5*np.vectorize(math.erfc, otypes=[float])(-x/math.sqrt(2)) @ p; below[0], below[-1] = 0, 1; return np.diff(below)


def noise():
    cp = gpu.cupy(); detector = dict(mesh_calibration=None, bit_depth=12, electrons_per_count=3.2, read_noise_e=4.0, pedestal_counts=100, sky_mag_arcsec2=20.0); camera = dict(width=640, height=480, horizontal_fov_deg=17, exposure_s=0.01, aperture_m=0.05); out, bad = [], []
    q = sensor_model.Sensor(camera, detector); scene = type('Scene', (), dict(sensor=q, stars=np.zeros((0, 3)), star_e=np.zeros(0)))(); card = sensor_gpu.SensorBatch(scene); n = 64; frames = np.arange(n); who = np.full(n, 3)

    def close(name, z, limit=5.0):
        if not abs(z) < limit:
            bad.append(f'{name}: {z:.1f} sigma')
    for e in (0.0, 1e-9, 0.7, 4.0, 28.0, 31.0, 300.0, 5000.0):
        image = cp.full((n, *card.shape), e); x = card.counts(image, who, frames); top = q.top; chance = count_chances(e + q.sky_e, q, top); have = cp.bincount(x.ravel(), minlength=top + 1).get(); size = have.sum(); want = chance*size
        # chi-square; counts that are expected less than 20 times are taken together, at each end
        k = np.flatnonzero(want >= 20); a, b = k[0], k[-1]; f, g = (np.r_[y[:a].sum(), y[a:b + 1], y[b + 1:].sum()] for y in (have, want)); f, g = f[g > 1e-3], g[g > 1e-3]; chi, free = float(((f - g)**2/g).sum()), len(g) - 1; p = 0.5*math.erfc(((chi/free)**(1/3) - 1 + 2/(9*free))*math.sqrt(9*free/2)/math.sqrt(2))
        value = np.arange(top + 1); mean = (chance*value).sum(); var = (chance*(value - mean)**2).sum(); fourth = (chance*(value - mean)**4).sum(); m = (have*value).sum()/size; v = (have*(value - mean)**2).sum()/size
        close(f'mean at {e:g}', (m - mean)/math.sqrt(var/size)); close(f'variance at {e:g}', (v - var)/math.sqrt((fourth - var**2)/size))
        for s in (4, 5):        # rare counts make the false alarms
            t = np.abs(value - mean) > s*math.sqrt(var); close(f'share beyond {s} sigma at {e:g}', (have[t].sum() - want[t].sum())/math.sqrt(max(want[t].sum(), 1)))
        if p < LEAST_P:
            bad.append(f'distribution at {e:g}: p {p:.1g}')
        out.append(f'{e:g} e: p {p:.2g}')
        z = (x.astype(cp.float64) - m)/math.sqrt(v); others = dict(right=(z[:, :, 1:]*z[:, :, :-1]), below=(z[:, 1:]*z[:, :-1]), image=(z[1:]*z[:-1]), camera=z*(card.counts(image, who + 1, frames).astype(cp.float64) - m)/math.sqrt(v), seed=z*(card.counts(image, who, frames, sensor_model.Sensor(camera, dict(detector, noise_seed=1))).astype(cp.float64) - m)/math.sqrt(v))
        for name, y in others.items():
            close(f'{name} at {e:g}', float(y.mean())*math.sqrt(y.size))
        part = card.counts(image[:7], who[:7], frames[20:27])
        if not bool((part == x[20:27]).all()):
            bad.append(f'the batch changes the noise at {e:g}')
    return not bad, f'{8*size:.2g} pixels; {", ".join(out)}; wrong: {bad[:4]}'


def faint(images=1200, batch=60):
    """The end of the noise that matters: how often M1 finds sources at its limit, with the noise of numpy and of the card. Same light, same M1."""
    cp = gpu.cupy(); profile = json.loads((ROOT/'contracts/camera-profiles/star_tracker.json').read_text(encoding='utf-8')); camera = dict({k: profile[k] for k in ('width', 'height', 'horizontal_fov_deg', 'exposure_s', 'aperture_m')}, profile='star_tracker')
    q = sensor_model.Sensor(camera, dict(mesh_calibration=None)); q.width, q.height = 640, 480; card = sensor_gpu.SensorBatch(type('Scene', (), dict(sensor=q, stars=np.zeros((0, 3)), star_e=np.zeros(0)))()); rng = np.random.default_rng(12)
    x, y = (a.ravel() + rng.uniform(-0.5, 0.5, a.size) for a in np.meshgrid(np.arange(16, 628, 20.0), np.arange(16, 468, 20.0))); step = np.arange(len(x)) % 8; mag = q.limiting_magnitude(5.0) + np.linspace(-0.6, 1.3, 8)[step]; light = np.zeros((480, 640)); sensor_model.add_points(light, x, y, q.electrons(mag), q.sigma, 0*x, 0*x)
    o = sr.Optics(q.f, q.f, 320.0, 240.0, q.sigma, q.gain, q.top); finder = m1_gpu.Finder(o, (480, 640), np.zeros((0, 3)), np.zeros(0), batch); same_light = cp.broadcast_to(cp.asarray(light), (batch, 480, 640)).copy(); found, false = np.zeros((2, 8)), np.zeros(2)
    for a in range(0, images, batch):
        frames = np.arange(a, a + batch); numpy_counts = np.stack([q.counts(q.expose(light, (9, int(f)))) for f in frames])
        for k in (0, 1):
            finder.room(batch)[:] = card.counts(same_light, np.full(batch, 9), frames) if k else cp.asarray(numpy_counts); s = finder.search(frames.tolist(), (frames*1.0).tolist(), np.tile(np.eye(3), (batch, 1, 1)), [None]*batch, [()]*batch)
            col, row = np.rint((s['u'] - 16)/20).astype(int), np.rint((s['v'] - 16)/20).astype(int); at = row*31 + col; ok = (col >= 0) & (col < 31) & (row >= 0) & (row < 23); near = ok.copy(); near[ok] = np.hypot(s['u'][ok] - x[at[ok]], s['v'][ok] - y[at[ok]]) < 1.5
            key = np.unique(s['image'][near]*1000 + at[near]) % 1000; found[k] += np.bincount(step[key], minlength=8); false[k] += (~near).sum()
    n = np.bincount(step)*images; share = found/n; z = (share[1] - share[0])/np.sqrt((share*(1 - share)).sum(0)/n + 1e-300); extra = (false[1] - false[0])/math.sqrt(false.sum())
    return bool(np.abs(z).max() < 4 and abs(extra) < 4 and found.min() > 100), f'{n.sum()} sources each; found with numpy {np.round(share[0], 4).tolist()}, card {np.round(share[1], 4).tolist()}; difference in sigma {np.round(z, 1).tolist()}; other spots {false[0]:.0f} and {false[1]:.0f} ({extra:+.1f})'


def corner_cases():
    """No stars, no light, an image full of a bright body, with and without earlier images."""
    sky = same.Sky('wide', 21); same.grid(sky, 3, 0.15, 1.0); o = sky.optics(); f = sky.flux(sky.mag); q = sky.q; bad = []; image = sky.image(9.0); r = sky.attitude(9.0); everywhere = np.array([[*r[:, 2], 1.5]]); flat = np.full((q.height, q.width), 100, np.uint16)
    past = [(sky.image(float(t)), sky.attitude(float(t)), float(t)) for t in range(1, 9)]
    for name, args in dict(no_stars=(image, r, 9.0, o, np.zeros((0, 3)), np.zeros(0)), flat=(flat, r, 9.0, o, sky.stars, f), covered=(image, r, 9.0, o, sky.stars, f)).items():
        for full in (False, True):
            memories = same.pair(o)
            for x in past if full else ():
                same.remember(memories, *x)
            a, b = same.both(*args, memories, everywhere if name == 'covered' else None, timed=False); wrong = same.difference(a, b, {k: [] for k in same.TOTAL}); bad += [f'{name}, memory {full}: {wrong}'] if wrong else []
    return not bad, '; '.join(bad[:3])


def whole_chain():
    """Both ways to run_image_chain.py: spots without noise are equal, runs are not mixed, and every program is recorded."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); world = tmp/'world'; small.make_world(world); found = []; args = ['--world', world, '--stars', world/'stars.npz', '--every', 5, '--target-free', 6, 10, '--to-hour', small.SECONDS/3600, '--noise', 'clean', 'noisy', '--workers', 2, '--catalogue-error', 0.2, 0.05, '--block', 30, '--images-only']
        for name, extra in (('cpu', []), ('card', ['--gpu'])):
            code, text = small.call(chain.main, *args, '--output', tmp/name, *extra)
            if code:
                return False, text[-1500:]
            parts = [dict(np.load(p)) for p in sorted((tmp/name/'parts').glob('*.npz'))]; found.append({k: np.concatenate([p[k] for p in parts]) for k in parts[0]})
        a, b = found; clean = [k for k in a if 'noisy' not in k and k not in ('truth', 'images')]; width = len(chain.image_spots.TRUTH_COLUMNS) + 4
        equal = {k: a[k].shape == b[k].shape and np.allclose(a[k], b[k], rtol=1e-6, atol=1e-9, equal_nan=True) for k in clean}; equal['truth'] = np.allclose(a['truth'][:, :width], b['truth'][:, :width], rtol=1e-6, atol=1e-6, equal_nan=True); equal['images'] = np.array_equal(a['images'][:, :4], b['images'][:, :4])
        code, text = small.call(chain.main, *args, '--output', tmp/'cpu', '--gpu'); mixed = code not in (0, None) and 'images_made_on' in text
        from tools import image_spots_gpu  # noqa: F401
        loaded = {Path(m.__file__).resolve().relative_to(ROOT).as_posix() for m in list(sys.modules.values()) if getattr(m, '__file__', None) and 'gpu' in Path(m.__file__).name and Path(m.__file__).resolve().is_relative_to(ROOT) and '.setup-cache' not in m.__file__ and 'verify' not in m.__file__}
        every = {p.relative_to(ROOT).as_posix() for folder in ('od', 'adapter', 'tools') for p in [*(ROOT/folder).glob('*gpu*.py'), *(ROOT/folder).glob('gpu_kernels/*.cu')] if not p.name.startswith(('verify_', 'compare_'))}
        missing = sorted((every ^ {*chain.GPU_SOURCES, *chain.GPU_RESULT_SOURCES}) | (loaded - set(chain.GPU_SOURCES)))      # every program for the card is recorded; those of the images with the images
        return all(equal.values()) and mixed and not missing and len(a['spots_clean']) > 50, f'{len(a["images"])} images, {len(a["spots_clean"])} spots and {len(a["fixed_clean"])} fixed lights without noise; equal: {equal}; a CPU run is not continued: {mixed}; not recorded: {missing}'


def main():
    same.native = type('Card', (), dict(SkyMemory=Memory, by_both=staticmethod(by_both)))      # the comparison of verify_m1_native.py, with the card in the place of C++
    checks = dict(light=light, blocks=blocks, noise=noise, faint=faint, star_tracker=same.sequence('star_tracker', 31, 0.2), wide=same.sequence('wide', 32, 0.2), wrong_attitude=same.sequence('star_tracker', 34, 1.0), without_noise=same.sequence('star_tracker', 33, 0.0, noise=False),
                  random_cameras=same.random_cameras([*range(1000, 1008), *same.TELLING]), corner_cases=corner_cases, chain=whole_chain)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); ap.add_argument('--only', nargs='+', choices=checks); ap.add_argument('--cameras', type=int, nargs=2, metavar=('FIRST', 'END'), help='other random cameras, by seed'); a = ap.parse_args()
    if a.cameras:
        checks['random_cameras'] = same.random_cameras(range(*a.cameras))
    try:
        print('INFO', json.dumps(gpu.describe()))
    except RuntimeError as error:
        print(f'FAIL {error}'); return 1
    for name, fn in checks.items():
        if not a.only or name in a.only:
            t0 = time.perf_counter(); check(name, fn); print(f'INFO {name}: {time.perf_counter() - t0:.1f} s', flush=True)
    if same.TOTAL['position']:
        for k, unit in (('position', 'px'), ('brightness', 'of the light'), ('sigma', 'of sigma'), ('direction', 'rad')):
            x = np.concatenate(same.TOTAL[k]); print(f'INFO {k}: largest {x.max():.2g} {unit} ({len(x)} spots)')
    print('FAIL ' + ', '.join(FAILED) if FAILED else 'PASS images and M1 on the graphics card'); return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
