"""Score M1 (od/m1.py) on existing rendered images. The only M1 program that reads masks and truth.

    python -B Simulation/tools/score_m1.py --side development [--outputs <Simulation/outputs>] [--report out.json] [--rows out.npz]

Image sets and the development / held-out split are fixed in tools/m1_image_split.json.
Read-only for the outputs folder.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import math
from pathlib import Path
import subprocess
import sys
import time
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from blocks.ideal_geometry import IdealGeometry, R_EARTH_M, quat_matrix  # noqa: E402
from blocks.trajectory_reader import TrajectoryReader  # noqa: E402
from od import m1  # noqa: E402

SPLIT = Path(__file__).with_name('m1_image_split.json')
ATMOSPHERE_M = 100e3; R_MOON_M = 1737.4e3; R_SUN_M = 695.7e6; BODY_MARGIN_RAD = 0.002
RESOLVED_DIAMETER_PX = 5.0
NAMES = ['set', 'observer', 'frame', 'target', 'u', 'v', 'diameter', 'lit', 'mask_px', 'light', 'peak', 'mask_u', 'mask_v',
         'whole', 'found', 'det_u', 'det_v', 'sigma', 'det_px', 'flux', 'edge_only', 'extra', 'length']


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def load_image(path):
    with Image.open(path) as im:
        return np.asarray(im)


def load_mask(path):
    a = load_image(path)
    return a[..., 0].astype(np.int32) + 256*a[..., 1].astype(np.int32)


def star_directions(run):
    """Catalogue directions the renderer used (fixed sky, one reference observer); not target truth."""
    found = sorted(run.glob('native/environment/apparent/*/*/directions.npz')) or sorted(run.glob('environment/apparent/*/*/directions.npz'))
    if not found:
        return None
    with np.load(found[0]) as z:
        return z['apparent_direction_gcrs']


def list_images(outputs, side):
    """[(set index, run folder, kind, observer, frame, rgb, mask)] of one side of the split."""
    sets = read_json(SPLIT)['sets']; out = []
    for index, (name, spec) in enumerate(sets.items()):
        run = Path(outputs)/spec['run']; seen = {}
        if spec['kind'] == 'autonomous':
            order = [o['observer_id'] for o in read_json(run/'scenario.json')['observers']]
            for ev in sorted((run/'capture/rendered/fleet/events').glob('*/*')):
                for f in read_json(ev/'manifest.json')['frames']:
                    seen[order.index(ev.parent.name), f['world_frame_index']] = (ev/f['rgb'], ev/f['instance_mask'])
        else:
            order = [o['observer_id'] for o in read_json(run/'scenario.json')['observers']]
            for d in sorted((run/'rendered'/spec['observer']/'frames').iterdir())[::spec['step']]:
                seen[order.index(spec['observer']), int(d.name)] = (d/'rgb_000000.png', d/'instance_000000.png')
        for (o, f), (rgb, mask) in sorted(seen.items()):
            here = spec.get('all') or ('development' if f < spec['split_frame'] else 'held_out')
            if here == side:
                out.append((index, str(run), spec['kind'], o, f, str(rgb), str(mask)))
    return out


_RUNS = {}


class Run:
    """Truth and camera of one run (scorer side)."""

    def __init__(self, run, kind):
        run = Path(run); self.s = read_json(run/'scenario.json'); self.kind = kind; self.stars = star_directions(run)
        if kind == 'autonomous':
            self.geo = IdealGeometry(self.s, TrajectoryReader(run/'native/trajectory.bin'))
            motion = read_json(run/'native/world.json')['motion'][:self.geo.N]
            self.diameter_m = 2*np.array([m['radius_m'] for m in motion])
        else:
            self.world = [json.loads(x) for x in (run/'worldstate.jsonl').read_text(encoding='utf-8').splitlines() if x]

    def pose(self, observer, frame):
        t = frame/self.s['fps']
        if self.kind == 'autonomous':
            g = self.geo; r, off = g.cams.pose(np.array([t]), np.array([observer]))
            p, _ = g.reader.sample(np.full(g.reader.n, t), np.arange(g.reader.n))
            position = p[g.N + observer] + off[0]
            bodies = [m1.known_body(np.zeros(3), R_EARTH_M + ATMOSPHERE_M, position),
                      m1.known_body(p[g.sun + 1], R_MOON_M, position, BODY_MARGIN_RAD),
                      m1.known_body(p[g.sun], R_SUN_M, position, BODY_MARGIN_RAD)]
            return r[0], position, bodies, p, (g.cams.width, g.cams.height, g.cams.fx, g.cams.fy)
        st = next(o for o in self.world[frame]['observers'] if o['observer_id'] == self.s['observers'][observer]['observer_id'])['state']
        cam = self.s['observers'][observer]['camera']; body = quat_matrix(st['quaternion_body_to_world_xyzw'])
        r = body @ quat_matrix(cam['body_from_camera']['quaternion_xyzw'])
        position = np.array(st['position_m']) + body @ np.array(cam['body_from_camera']['translation_m'], dtype=float)
        f = cam['width']/(2*math.tan(math.radians(cam['horizontal_fov_deg'])/2))
        return r, position, [m1.known_body(np.zeros(3), R_EARTH_M + ATMOSPHERE_M, position)], None, (cam['width'], cam['height'], f, f)


def truth_rows(run, observer, frame, r, position, p, camera):
    """In-image targets: (mask value, u, v, bounding diameter px, sunlit and not behind Earth)."""
    g = run.geo; w, h, fx, fy = camera; d = p[:g.N] - position; c = d @ r; z = c[:, 2]
    with np.errstate(divide='ignore', invalid='ignore'):
        u = fx*c[:, 0]/z + w/2; v = fy*c[:, 1]/z + h/2
    ok = np.flatnonzero((z > 0) & (u >= 0) & (u < w) & (v >= 0) & (v < h))
    sun = p[g.sun]/np.linalg.norm(p[g.sun]); out = []
    for i in ok:
        along = p[i] @ sun; lit = along > 0 or np.linalg.norm(p[i] - along*sun) > R_EARTH_M
        tau = np.clip(-(position @ d[i])/(d[i] @ d[i]), 0, 1)
        lit = lit and np.linalg.norm(position + tau*d[i]) >= R_EARTH_M
        out.append((i + 1, u[i], v[i], run.diameter_m[i]*fx/np.linalg.norm(d[i]), lit))
    return out


def on_cube_seam(direction):
    """True on the edges of the six-image star cube, where the renderer leaves faint fixed specks."""
    a = np.sort(np.abs(direction))
    return bool(a[2] - a[1] < 0.002)


def score_image(item):
    index, folder, kind, observer, frame, rgb_path, mask_path = item
    run = _RUNS.get(folder) or _RUNS.setdefault(folder, Run(folder, kind))
    r, position, bodies, p, camera = run.pose(observer, frame); w, h, fx, fy = camera
    image = load_image(rgb_path); mask = load_mask(mask_path)
    t0 = time.perf_counter()
    s = m1.detect(image, r, fx, fy, w/2, h/2, stars=run.stars, bodies=bodies)
    seconds = time.perf_counter() - t0
    at = np.flatnonzero(mask); label = mask.ravel()[at]; my, mx = np.divmod(at, w)
    light = image.reshape(-1, image.shape[-1])[at, :3].astype(int).sum(1)
    known = {int(k) for k in np.unique(label)}
    if p is not None:
        listed = truth_rows(run, observer, frame, r, position, p, camera)
    else:  # persistent runs: only the mask centre is used, for false-alarm bookkeeping
        listed = [(k, mx[label == k].mean() + .5, my[label == k].mean() + .5, math.sqrt((label == k).sum())*2, True) for k in known]
    known -= {int(t[0]) for t in listed}  # centre outside the image but some pixels inside
    listed += [(k, mx[label == k].mean() + .5, my[label == k].mean() + .5, np.nan, False) for k in known]
    wanted = s['kind'] != m1.STAR; explained = np.zeros(len(wanted), bool); rows = []
    for k, u, v, diameter, lit in listed:
        own = label == k; n = int(own.sum()); size = diameter if diameter == diameter else 20.0
        reach = max(3.0, 0.6*size + 2.0)
        if n:
            x0, x1, y0, y1 = mx[own].min(), mx[own].max() + 1, my[own].min(), my[own].max() + 1
            on_object = (s['u'] > x0 - 3) & (s['u'] < x1 + 3) & (s['v'] > y0 - 3) & (s['v'] < y1 + 3)
            whole = x0 > 0 and y0 > 0 and x1 < w and y1 < h
        else:
            on_object = np.zeros(len(wanted), bool); whole = min(u, v, w - u, h - v) > size/2
        distance = np.hypot(s['u'] - u, s['v'] - v); close = wanted & ((distance <= reach) | on_object)
        explained |= close
        hit = np.flatnonzero(close & (s['kind'] == m1.TARGET))
        j = hit[np.argmax(s['flux'][hit])] if len(hit) else -1
        rows.append([index, observer, frame, k, u, v, diameter, lit, n, light[own].sum(), light[own].max() if n else 0,
                     mx[own].mean() + .5 if n else np.nan, my[own].mean() + .5 if n else np.nan, whole, j >= 0,
                     *( [s['u'][j], s['v'][j], s['sigma_px'][j], s['pixels'][j], s['flux'][j]] if j >= 0 else [np.nan]*5),
                     j < 0 and bool(close.any()), max(0, len(hit) - 1),
                     (s['box'][j, 2:] - s['box'][j, :2]).max() if j >= 0 else np.nan])
    false = np.flatnonzero((s['kind'] == m1.TARGET) & ~explained)
    alarms = [[index, observer, frame, s['u'][j], s['v'][j], s['flux'][j], s['pixels'][j], on_cube_seam(s['direction'][j])] for j in false]
    return rows, alarms, [index, seconds, int((s['kind'] == m1.STAR).sum())]


def percentiles(x):
    return [round(float(q), 3) for q in np.percentile(x, [50, 95, 99])] if len(x) else [None]*3


def table(title, header, rows):
    print(f'\n{title}'); print(' | '.join(header))
    for r in rows:
        print(' | '.join('-' if x is None else str(x) for x in r))


def noise_split(t, a):
    """Angular noise of tracks: per-track mean offset (bias) and scatter around it (random), per axis, px."""
    order = np.lexsort((a['frame'][t], a['target'][t], a['observer'][t], a['set'][t])); t = t[order]
    key = np.stack([a['set'][t], a['observer'][t], a['target'][t]], 1); f = a['frame'][t]
    cut = np.flatnonzero(np.r_[True, (key[1:] != key[:-1]).any(1) | (f[1:] - f[:-1] > 10)]); stop = np.r_[cut[1:], len(t)]
    e = np.stack([a['det_u'][t] - a['u'][t], a['det_v'][t] - a['v'][t]], 1); mean, within, lag, count = [], [], [], []
    for i, j in zip(cut, stop):
        if j - i < 10:
            continue
        x = e[i:j]; c = x - x.mean(0); mean.append(x.mean(0)); within.append((c*c).sum()/(2*(j - i - 1))); count.append(j - i)
        step = f[i + 1:j] - f[i:j - 1] == 1
        if step.sum() >= 5 and (c*c).sum() > 0:
            lag.append(((c[1:]*c[:-1])[step].sum()/step.sum())/((c*c).sum()/(j - i)))
    if not mean:
        return None
    mean = np.array(mean); count = np.array(count)
    return dict(tracks=len(mean), frames=int(count.sum()), random_px=round(float(np.sqrt(np.average(within, weights=count - 1))), 3),
                track_bias_rms_px=round(float(np.sqrt((mean**2).mean())), 3), overall_bias_px=[round(float(x), 3) for x in e.mean(0)],
                lag1_correlation=round(float(np.average(lag)), 2) if lag else None)


def summarise(rows, alarms, images, sets):
    a = dict(zip(NAMES, np.array(rows, dtype=float).reshape(-1, len(NAMES)).T)); names = list(sets); out = {}
    images = np.array(images, dtype=float); alarms = np.array(alarms, dtype=float).reshape(-1, 8)
    cam = np.array([sets[n]['kind'] == 'autonomous' for n in names])[a['set'].astype(int)]
    arcsec = math.degrees(1/(1024/(2*math.tan(math.radians(15)))))*3600; out['arcsec_per_px_at_centre'] = round(arcsec, 2)
    err = np.hypot(a['det_u'] - a['u'], a['det_v'] - a['v']); oracle = np.hypot(a['mask_u'] - a['u'], a['mask_v'] - a['v'])
    seen = cam & (a['mask_px'] > 0) & (a['light'] > 0) & (a['whole'] > 0) & np.isfinite(a['diameter']); found = a['found'] > 0
    point = a['diameter'] < RESOLVED_DIAMETER_PX

    def accuracy(select, label):
        q = percentiles(err[select & found]); o = percentiles(oracle[select])
        pull = np.sqrt(((err[select & found]/a['sigma'][select & found])**2).mean()/2) if (select & found).any() else None
        return [label, int((select & found).sum()), *q, *[None if x is None else round(x*arcsec, 1) for x in q], *o, None if pull is None else round(float(pull), 2)]

    head = ['class', 'n', 'med px', 'p95', 'p99', 'med "', 'p95 "', 'p99 "', 'mask med', 'mask p95', 'mask p99', 'pull']
    out['centroid'] = [accuracy(seen & point, 'point-like, all')]
    for i, n in enumerate(names):
        for sel, tag in ((point, 'point'), (~point, 'resolved')):
            if (seen & sel & (a['set'] == i)).any():
                out['centroid'].append(accuracy(seen & sel & (a['set'] == i), f'{tag}, {n}'))
    for lo, hi in ((0, 1), (1, 2), (2, 5), (5, 20), (20, 60), (60, 1e9)):
        sel = seen & (a['diameter'] >= lo) & (a['diameter'] < hi)
        if sel.any():
            out['centroid'].append(accuracy(sel, f'diameter {lo}-{hi:g} px'))
    table('Centroid error against the projected target centre', head, out['centroid'])

    def rate(select, label):
        n = int(select.sum()); k = int((select & found).sum())
        return [label, n, k, round(100*k/n, 1) if n else None]
    out['detection_brightness'] = [rate(seen & point & (a['peak'] >= lo) & (a['peak'] < hi), f'{lo}-{hi - 1}')
                                   for lo, hi in ((1, 7), (7, 13), (13, 25), (25, 50), (50, 100), (100, 200), (200, 766))]
    table('Point-like detection by brightest target pixel (R+G+B, 0-765); target has a lit mask pixel', ['peak', 'images', 'found', '%'], out['detection_brightness'])
    out['detection_size'] = [rate(seen & (a['diameter'] >= lo) & (a['diameter'] < hi), f'{lo}-{hi:g}') for lo, hi in ((0, 1), (1, 2), (2, 5), (5, 20), (20, 60), (60, 1e9))]
    table('Detection by apparent bounding diameter (px)', ['diameter', 'images', 'found', '%'], out['detection_size'])
    geometric = cam & (a['lit'] > 0) & np.isfinite(a['diameter']) & (a['whole'] > 0)
    out['detection_geometric'] = [rate(geometric & (a['diameter'] >= lo) & (a['diameter'] < hi), f'{lo}-{hi:g}') for lo, hi in ((0, 1), (1, 2), (2, 5), (5, 20), (20, 1e9))]
    out['drawn'] = [[f'{lo}-{hi:g}', int((geometric & (a['diameter'] >= lo) & (a['diameter'] < hi)).sum()),
                     int((geometric & (a['mask_px'] > 0) & (a['diameter'] >= lo) & (a['diameter'] < hi)).sum()),
                     int((geometric & (a['mask_px'] > 0) & (a['light'] > 0) & (a['diameter'] >= lo) & (a['diameter'] < hi)).sum())] for lo, hi in ((0, 1), (1, 2), (2, 5), (5, 20), (20, 1e9))]
    table('Same, over every sunlit target whose centre is in the image (renderer may draw nothing)', ['diameter', 'images', 'found', '%'], out['detection_geometric'])
    table('What the renderer drew for those', ['diameter', 'in image', 'has mask pixel', 'mask pixel is lit'], out['drawn'])
    per = []
    for i, n in enumerate(names):
        k = images[:, 0] == i
        if k.any():
            own = a['set'] == i
            per.append([n, int(k.sum()), int((alarms[:, 0] == i).sum()), int(alarms[alarms[:, 0] == i, 7].sum()), round(float((alarms[:, 0] == i).sum()/k.sum()), 4), int(a['extra'][own].sum()),
                        int(a['edge_only'][own].sum()), round(1000*float(np.median(images[k, 1])), 1), round(1000*float(np.percentile(images[k, 1], 99)), 1), round(float(images[k, 2].mean()), 1)])
    out['images'] = per
    table('Per set', ['set', 'images', 'false alarms', 'on sky-cube seams', 'per image', 'extra fragments', 'edge only', 'median ms', 'p99 ms', 'stars/image'], per)
    out['noise'] = {}
    for tag, sel in (('point-like', point), ('resolved', ~point)):
        for i, n in [*enumerate(names), (None, 'all')]:
            t = np.flatnonzero(seen & sel & found & ((a['set'] == i) if i is not None else True)); x = noise_split(t, a) if len(t) else None
            if x:
                out['noise'][f'{tag}, {n}'] = x
    print('\nAngular noise of tracks (per axis, tracks of 10 images or more):')
    for k, x in out['noise'].items():
        print(' ', k, x)
    return out


def find_outputs():
    """Simulation/outputs of this checkout, or of the main checkout when this is a git worktree."""
    here = ROOT/'outputs'; needed = read_json(SPLIT)['sets']['population']['run']
    if (here/needed).is_dir():
        return here
    git = subprocess.run(['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    main = Path(git).parent/'Simulation/outputs' if git else here
    return main if (main/needed).is_dir() else here


def run(side, outputs, workers=4, rows_path=None):
    sets = read_json(SPLIT)['sets']; items = list_images(outputs, side)
    rows, alarms, images = [], [], []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for r, f, i in pool.map(score_image, items, chunksize=16):
            rows += r; alarms += f; images.append(i)
    print(f'{side}: {len(items)} images')
    result = dict(side=side, params=m1.DEFAULTS, images_total=len(items), **summarise(rows, alarms, images, sets))
    if rows_path:
        np.savez(rows_path, names=NAMES, rows=np.array(rows, float), alarms=np.array(alarms, float).reshape(-1, 8), images=np.array(images, float))
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--side', choices=['development', 'held_out'], default='development')
    p.add_argument('--outputs', type=Path, default=find_outputs()); p.add_argument('--workers', type=int, default=4)
    p.add_argument('--report', type=Path); p.add_argument('--rows', type=Path)
    a = p.parse_args(); result = run(a.side, a.outputs, a.workers, a.rows)
    if a.report:
        a.report.write_text(json.dumps(result, indent=1), encoding='utf-8')


if __name__ == '__main__':
    main()
