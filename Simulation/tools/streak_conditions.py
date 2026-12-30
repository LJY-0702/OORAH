"""Under which conditions is a target a point, an elongated spot or a line (V2-18)? Tables, and how often it happens in designed worlds.

    python -B Simulation/tools/streak_conditions.py --worlds <folder with designed-world-1..3> --report out.json [--seeds 1 2 3] [--figure out.png]

Reads truth (positions, ranges, magnitudes) of development worlds; the acceptance seeds 101-103 are refused.
The worlds were made for the older camera (V <= 7, 17 deg). For the newer one the same sightings are converted; `in_field` keeps those
that fall into its 4 deg field.
"""
import argparse
import json
import math
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import sensor_model as model, streaks  # noqa: E402
from blocks.ideal_geometry import IdealGeometry  # noqa: E402
from blocks.trajectory_reader import TrajectoryReader  # noqa: E402
from od.data import pass_gap_frames  # noqa: E402
from tools.score_m1_sensor import seed_of  # noqa: E402

CAMERAS = ('star_tracker', 'star_tracker_new')
SPEEDS_KM_S, RANGES_KM = (1, 5, 10, 15), (50, 100, 200, 500, 1000, 2000, 4000)
WINDOWS_S = (1, 5, 10, 30)          # curvature is measured over these times around the middle of a pass


def profile(name):
    return json.loads((ROOT/f'contracts/camera-profiles/{name}.json').read_text(encoding='utf-8'))


def camera(name):
    """(profile, sensor of one frame) of a camera by name; nothing here is tied to one camera."""
    p = profile(name); return p, model.Sensor(dict(p, profile=name), single_frame=True)


def exposures(p):
    """Rows of the tables: what is exposed or added up. (label, seconds from first to last light, light time)."""
    out = [('one frame', p['exposure_s'], p['exposure_s'])]; k = p.get('frame_stack')
    return out + ([(f'sum of {k["frames"]} frames', (k['frames'] - 1)*k['period_s'] + p['exposure_s'], k['frames']*p['exposure_s'])] if k else [])


def one_frame_limit(p):
    """Faintest still source in one frame. The published limit is that of a finished measurement: the sum of N frames reaches 1.25 log10(N) deeper."""
    return p['limiting_mag'] - 1.25*math.log10(p.get('frame_stack', {}).get('frames', 1))


def conditions(name):
    p, q = camera(name); w = float(streaks.spot_width(q.sigma)); rows = []
    for label, seconds, _ in exposures(p):
        rows.append(dict(exposure=label, seconds=seconds, range_km={str(v): {kind: round(float(streaks.range_for(k*w, v*1e3, seconds, q.f))/1e3, 1) for kind, k in (('elongated', streaks.LIMITS[0]), ('line', streaks.LIMITS[1]))} for v in SPEEDS_KM_S},
                         length_px={str(v): [round(float(streaks.length_px(streaks.rate(v*1e3, r*1e3), seconds, q.f)), 3) for r in RANGES_KM] for v in SPEEDS_KM_S}))
    return dict(camera=name, focal_px=q.f, pixel_arcsec=math.degrees(1/q.f)*3600, exposure_s=p['exposure_s'], period_s=1/p['fps'], spot_width_px=w, elongated_px=streaks.LIMITS[0]*w, line_px=streaks.LIMITS[1]*w,
                rate_deg_s={k: round(math.degrees(l*w/(p['exposure_s']*q.f)), 3) for k, l in zip(('elongated', 'line'), streaks.LIMITS)}, ranges_km=RANGES_KM, rows=rows)


class World:
    def __init__(self, folder, release=None):
        self.seed = seed_of(folder, release); folder = Path(folder); self.scenario = json.loads((folder/'scenario.json').read_text(encoding='utf-8')); self.reader = TrajectoryReader(folder/'native/trajectory.bin'); self.geometry = g = IdealGeometry(self.scenario, self.reader); parts = []
        for path in sorted((folder/'measurements/ideal').glob('truth-*.npz')):
            with np.load(path) as a, np.load(path.with_name(path.name.replace('truth', 'l1'))) as b:
                parts.append((b['frame'], b['observer'], a['instance_id'], a['range_m'], a['angular_rate_rad_s'], a['apparent_mag']))
        frame, observer, ids, self.range_m, self.rate, self.mag = (np.concatenate(x) for x in zip(*parts)); order = np.argsort(g.ids); self.target = order[np.searchsorted(g.ids[order], ids)]
        self.frame, self.observer = frame.astype(np.int64), observer.astype(np.int64); self.t = self.frame/g.fps

    def passes(self):
        """Rows of every pass: one observer, one target, no gap longer than od.data.PASS_GAP_S."""
        order = np.lexsort((self.frame, self.target, self.observer)); o, n, f = self.observer[order], self.target[order], self.frame[order]
        return np.split(order, np.flatnonzero((o[1:] != o[:-1]) | (n[1:] != n[:-1]) | (f[1:] - f[:-1] > pass_gap_frames(self.geometry.fps))) + 1)


def shares(length, mag, limit, sigma, field):
    """How often each kind occurs, and how often the spread light is still found."""
    k = streaks.kind(length, sigma); seen = mag <= streaks.limit_mag(limit, length, sigma); x = dict(sightings=len(length), median_px=round(float(np.median(length)), 3), p95_px=round(float(np.percentile(length, 95)), 3), max_px=round(float(length.max()), 2))
    x.update({f'{name}_pct': round(100*float((k == i).mean()), 2) for i, name in enumerate(streaks.KINDS)}); x.update({f'{name}_found_pct': round(100*float(((k == i) & seen).mean()), 2) for i, name in enumerate(streaks.KINDS)})
    x['at_least_1_px_pct'], x['at_least_2_px_pct'] = (round(100*float((length >= a).mean()), 2) for a in (1, 2)); return dict(x, in_field=field)


def occurrence(worlds, name):
    p, q = camera(name); out = {}; parts = []
    for w in worlds:
        ok = (w.t > .5) & (w.t < w.reader.duration - .5); t, o, n = w.t[ok], w.observer[ok], w.target[ok]; paths = streaks.Paths(w.geometry, q.f, (q.width, q.height)); u, v = paths.pixels(t, o, n)
        parts.append(np.stack([np.hypot(*paths.streak(t, o, n, p['exposure_s'])), np.hypot(*paths.streak(t, o, n, p['exposure_s'], True)), w.mag[ok], (u >= 0) & (u < q.width) & (v >= 0) & (v < q.height), w.rate[ok]*q.f, np.full(ok.sum(), w.seed)]))
    camera_px, star_px, mag, inside, speed, seed = np.concatenate(parts, 1); inside = inside > 0; still = one_frame_limit(p)
    out['one frame, against the turning camera'] = shares(camera_px, mag, still, q.sigma, False); out['one frame, against the stars'] = shares(star_px, mag, still, q.sigma, False)
    if not inside.all():
        out['one frame, in the field of this camera'] = shares(camera_px[inside], mag[inside], still, q.sigma, True)
    for label, seconds, _ in exposures(p)[1:]:
        out[label] = shares(speed*seconds, mag, p['limiting_mag'], q.sigma, False)
    out['planner: at least 1 px per seed'] = {str(int(s)): round(100*float((star_px[seed == s] >= 1).mean()), 2) for s in np.unique(seed)}
    w = float(streaks.spot_width(q.sigma)); gap = speed*(1/p['fps'] - p['exposure_s'])  # one frame per period, added up
    out['one frame every period, added up'] = dict(period_s=1/p['fps'], step_median_px=round(float(np.median(speed))/p['fps'], 2), gap_visible_pct=round(100*float((gap >= w).mean()), 2),
                                                 pieces_with_length_pct=round(100*float(((gap >= w) & (star_px >= w)).mean()), 2), smooth_line_pct=round(100*float((gap < w).mean()), 2))
    return out


def curvature(worlds, name):
    """Distance of the path from the straight line between its ends, px, over windows around the middle of each pass and over all of it."""
    p, q = camera(name); w_px = float(streaks.spot_width(q.sigma)); rows = {(s, m): [] for s in (*WINDOWS_S, 'whole pass') for m in ('camera', 'stars')}; seconds = []
    for w in worlds:
        paths = streaks.Paths(w.geometry, q.f, (q.width, q.height))
        for rows_of in w.passes():
            t, o, n = w.t[rows_of], w.observer[rows_of[0]], w.target[rows_of[0]]; u, v = paths.pixels(t, o, n); inside = (u >= 0) & (u < q.width) & (v >= 0) & (v < q.height)
            if inside.sum() < 10:
                continue
            t = t[inside]; middle = (t[0] + t[-1])/2; seconds.append(t[-1] - t[0])
            for window in (*WINDOWS_S, 'whole pass'):
                half = (t[-1] - t[0])/2 if window == 'whole pass' else window/2
                if half > (t[-1] - t[0])/2 + 1e-9:
                    continue
                x = np.linspace(middle - half, middle + half, 41)
                for mode in ('camera', 'stars'):
                    a, b = paths.pixels(x, o, n, middle if mode == 'stars' else None); rows[window, mode].append((streaks.sagitta(a, b), math.hypot(a[-1] - a[0], b[-1] - b[0])))
    out = dict(passes=len(seconds), median_seconds=round(float(np.median(seconds)), 1), visible_from_px=round(w_px, 2), windows=[])
    for (window, mode), x in rows.items():
        if x:
            x = np.array(x); out['windows'].append(dict(seconds=window, frame='turning camera' if mode == 'camera' else 'fixed to the stars', passes=len(x), median_px=round(float(np.median(x[:, 0])), 3), p95_px=round(float(np.percentile(x[:, 0], 95)), 3),
                                                        median_path_px=round(float(np.median(x[:, 1])), 1), bow_share_of_path_pct=[round(100*float(np.percentile(x[:, 0]/x[:, 1], p)), 3) for p in (50, 95)], bow_above_2_pct_of_path_pct=round(100*float((x[:, 0] > .02*x[:, 1]).mean()), 1), visible_pct=round(100*float((x[:, 0] >= w_px).mean()), 1)))
    return out


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); a.add_argument('--worlds', type=Path); a.add_argument('--seeds', type=int, nargs='+', default=[1, 2, 3]); a.add_argument('--report', type=Path); a.add_argument('--figure', type=Path); a = a.parse_args()
    out = dict(conditions=[conditions(n) for n in CAMERAS]); worlds = [World(a.worlds/f'designed-world-{s}') for s in a.seeds] if a.worlds else []
    if worlds:
        out['worlds'] = dict(seeds=[w.seed for w in worlds], sightings=sum(len(w.t) for w in worlds)); out['occurrence'] = {n: occurrence(worlds, n) for n in CAMERAS}; out['curvature'] = {n: curvature(worlds, n) for n in CAMERAS}
    text = json.dumps(out, indent=1); print(text)
    if a.report:
        a.report.write_text(text + '\n', encoding='utf-8')
    if a.figure:
        from tools.streak_figure import draw
        draw(a.figure, out)


if __name__ == '__main__':
    main()
