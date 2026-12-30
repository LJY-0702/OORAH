"""Pictures of streaks (V2-18): the same passes as single frames and as the sum of several frames, for run_stage.py --streaks and for reports.

    python -B Simulation/tools/build_streak_view.py --world <designed world> --stars <star cache of score_m1_sensor.py> --output <new folder>
        [--cameras star_tracker star_tracker_new] [--stills]

Every pixel is light of the sensor model (adapter/sensor_scene.py) at the target's true position; nothing is drawn by hand. Two kinds of sum:
    fixed   the camera's own pixels: stars trail as well
    stars   every frame moved back by the camera's turn (od/stack.py): stars stay points and only the target trails
For each camera two passes are chosen by rule, not by looks: `typical`, about the median length of all sightings, and `line`, a streak of about three spot widths. Both are bright
enough to stay visible in the sum: a moving target puts its light on new pixels in every frame, while the noise of all frames adds up
everywhere, so N frames cost it 1.25 log10(N) magnitudes instead of helping it.
Frames are taken once per period of the camera (1 / fps). --stills also writes PNGs with noise. The seeds of the acceptance and show worlds need --release.
"""
import argparse
import base64
import copy
import io
import json
import math
from pathlib import Path
import sys

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import sensor_scene, streaks  # noqa: E402
from adapter.provenance import sha256_file  # noqa: E402
from od import stack  # noqa: E402
from tools.streak_conditions import World, camera, one_frame_limit  # noqa: E402

SCHEMA = 'bastion.streak-view/1'
CROP = 460, 312                 # px of the picture; twice this size fills half of a 1080p page
MOST_FRAMES = 60
FILL = .8                       # the path covers about this share of the picture
LINE_WIDTHS = 3                 # wanted length of the `line` pass, in spot widths
SOFT = 2.0                      # display: light of this many sigma of the noise begins to be compressed


class Scenes:
    """The sensor scene of one world with any camera on the same mounts."""

    def __init__(self, world, name, stars, vmag, noise, star_limit=None):
        self.world = world; self.profile, self.sensor = camera(name); p = self.profile; s = copy.deepcopy(world.scenario); block = {k: p[k] for k in ('width', 'height', 'horizontal_fov_deg', 'exposure_s', 'aperture_m')}
        for o in s['observers']:
            o['camera'].update(block, profile=name)
        s['fps'] = p['fps']; keep = vmag <= (star_limit or p['limiting_mag'])  # pictures: a camera does not show fainter stars
        self.sensor.settings.update(noise=noise, mesh_calibration=None); self.scene = sensor_scene.SensorScene(s, world.reader.path, dict(settings=self.sensor.settings, mesh_sphere_albedo={}), stars[keep], vmag[keep], single_frame=True)
        self.paths = streaks.Paths(world.geometry, self.sensor.f, (self.sensor.width, self.sensor.height))

    def frames(self, observer, times):
        """[(counts, world-from-camera)] at these moments, and the records of the targets."""
        out, records = [], []
        for t in times:
            light, seen = self.scene.light(observer, t*self.scene.geo.fps); out.append((self.scene.sensor.counts(self.scene.sensor.expose(light, (observer, round(t*1e4)))), self.scene.geo.cams.pose(np.array([t]), np.array([observer]))[0][0])); records.append(seen)
        return out, records


def choose(scenes, stars, vmag):
    """{'typical': (rows of the pass, middle time), 'line': ...}: rules only."""
    w, q, p = scenes.world, scenes.sensor, scenes.profile; found = []; edge = MOST_FRAMES/2/p['fps'] + 1
    ok = (w.t > 1) & (w.t < w.reader.duration - 1); median = float(np.median(np.hypot(*scenes.paths.streak(w.t[ok], w.observer[ok], w.target[ok], p['exposure_s']))))
    for rows in w.passes():
        t, o, n = w.t[rows], w.observer[rows[0]], w.target[rows[0]]; u, v = scenes.paths.pixels(t, o, n); near = np.flatnonzero((np.abs(u - q.width/2) < (q.width - CROP[0])/2) & (np.abs(v - q.height/2) < (q.height - CROP[1])/2) & (t > edge) & (t < w.reader.duration - edge))
        if len(near) < 3:
            continue
        length = np.hypot(*scenes.paths.streak(t[near], o, n, p['exposure_s'])); k = near[np.argmin(np.abs(length - median))]; k_line = near[np.argmin(np.abs(length - LINE_WIDTHS*streaks.spot_width(q.sigma)))]
        for what, i in (('typical', k), ('line', k_line)):
            l = float(length[np.flatnonzero(near == i)[0]]); wide = w.geometry.size_m[n]/w.range_m[rows[i]]*q.f
            if wide < q.settings['hand_over_px'][0] and w.mag[rows[i]] < streaks.limit_mag(one_frame_limit(p), l, q.sigma) - 1.25*math.log10(frame_count(l/(p['exposure_s']*p['fps']), min(CROP))):
                found.append((what, l, rows[i], len(near)))
    aim = dict(typical=median, line=LINE_WIDTHS*float(streaks.spot_width(q.sigma))); out = {}
    for what, wanted in aim.items():
        close = [x for x in found if x[0] == what and (what == 'typical' or x[1] >= streaks.LIMITS[1]*streaks.spot_width(q.sigma))]
        if close:
            close.sort(key=lambda x: abs(x[1] - wanted)); close = [x for x in close if abs(x[1] - wanted) <= max(.1*wanted, abs(close[0][1] - wanted))]
            out[what] = max(close, key=lambda x: _stars_near(scenes, x[2], stars[vmag <= p['limiting_mag']]))[2]
    return out, len({x[2] for x in found if x[0] == 'typical'}), int(sum(x[0] == 'line' and x[1] >= streaks.LIMITS[1]*streaks.spot_width(q.sigma) for x in found))


def frame_count(step_px, room_px):
    """Frames until the path fills its share of the picture."""
    return min(MOST_FRAMES, max(3, int(FILL*room_px/step_px) + 1))


def _stars_near(scenes, row, stars):
    w, q = scenes.world, scenes.sensor; r, _ = w.geometry.cams.pose(np.array([w.t[row]]), w.observer[row:row + 1]); c = stars @ r[0]; u, v = scenes.paths.pixels(w.t[row], w.observer[row], w.target[row]); ok = c[:, 2] > .5
    return int(((np.abs(q.f*c[ok, 0]/c[ok, 2] + q.width/2 - u) < CROP[0]/2) & (np.abs(q.f*c[ok, 1]/c[ok, 2] + q.height/2 - v) < CROP[1]/2)).sum())


def grey(electrons, sigma, top):
    """8-bit picture for people; the same fixed curve for every frame, so nothing flickers. Not for measurement."""
    return np.rint(255*np.clip(np.arcsinh(np.maximum(electrons, 0)/(SOFT*sigma))/math.asinh(top/(SOFT*sigma)), 0, 1)).astype(np.uint8)


def pictures(scenes, row, times=None, crop=CROP):
    """One pass around `row`: single frames, both sums after every frame, and the numbers that belong to them."""
    w, q, p = scenes.world, scenes.sensor, scenes.profile; o, n, middle = int(w.observer[row]), int(w.target[row]), float(w.t[row]); period = 1/p['fps']; u, v = (float(x) for x in scenes.paths.pixels(middle, o, n))
    if times is None:
        step = float(np.hypot(*(np.array(scenes.paths.pixels(middle + period/2, o, n)) - scenes.paths.pixels(middle - period/2, o, n)))); direction = np.array(scenes.paths.streak(middle, o, n, p['exposure_s'])); direction = np.abs(direction/np.hypot(*direction))
        room = min(crop[0]/max(direction[0], 1e-9), crop[1]/max(direction[1], 1e-9)); count = frame_count(step, room); times = middle + (np.arange(count) - (count - 1)/2)*period
    x0, y0 = (min(size - c, max(0, round(at - c/2))) for at, c, size in ((u, crop[0], q.width), (v, crop[1], q.height))); cut = np.s_[y0:y0 + crop[1], x0:x0 + crop[0]]
    shots, records = scenes.frames(o, times); reference = w.geometry.cams.pose(np.array([middle]), np.array([o]))[0][0]; pedestal, gain = q.settings['pedestal_counts'], q.gain
    single = [(c[cut].astype(np.int64) - pedestal)*gain for c, _ in shots]; fixed = np.cumsum(single, 0)
    aligned = np.cumsum([(stack.add([c], [r], reference, q.f, q.width/2, q.height/2, q.top).image[cut] - pedestal)*gain for c, r in shots], 0)
    own = [next((x for x in seen if x['label'] == n + 1), None) for seen in records]; a, b = scenes.paths.pixels(times, o, n); a_s, b_s = scenes.paths.pixels(times, o, n, middle); g = w.geometry
    target_p, target_v = g.reader.sample(times, n); own_p, own_v = g.reader.sample(times, g.N + o); d = target_p - own_p; relative = target_v - own_v; r = np.linalg.norm(d, axis=1); along = np.einsum('ij,ij->i', d, relative)/r
    rows = [dict(range_km=float(r[k]/1e3), speed_km_s=float(np.linalg.norm(relative[k])/1e3), across_km_s=float(math.sqrt(max(0, relative[k] @ relative[k] - along[k]**2))/1e3), streak_px=float(x['streak_px']) if x else 0.0, mag=x['mag'] if x else None) for k, x in enumerate(own)]
    k = len(times)//2; return dict(single=single, fixed=list(fixed), stars=list(aligned)), dict(
        observer=o, target_row=n, time_s=[float(t) for t in times], exposure_s=p['exposure_s'], period_s=period, frames=len(times), pixel_arcsec=math.degrees(1/q.f)*3600, rows=rows, middle=k, spot_width_px=float(streaks.spot_width(q.sigma)),
        kind=streaks.KINDS[int(streaks.kind(rows[k]['streak_px'], q.sigma))], step_px=float(math.hypot(a[k] - a[k - 1], b[k] - b[k - 1])), bow_fixed_px=streaks.sagitta(a, b), bow_stars_px=streaks.sagitta(a_s, b_s),
        path_px=float(math.hypot(a[-1] - a[0], b[-1] - b[0])), origin=[int(x0), int(y0)], paths=dict(fixed=np.round(np.stack([a - x0, b - y0], 1), 2).tolist(), stars=np.round(np.stack([a_s - x0, b_s - y0], 1), 2).tolist()))


def png(image):
    buffer = io.BytesIO(); Image.fromarray(image).save(buffer, 'PNG', optimize=True); return buffer.getvalue()


def show(q, kind, k, count, light):
    return grey(light, q_noise(q)*(1 if kind == 'single' else math.sqrt(count)), q.gain*(q.top - q.settings['pedestal_counts']))


def q_noise(q):
    return math.sqrt(q.read_e**2 + q.sky_e)


def load_stars(path, epoch):
    with np.load(path) as z:
        if str(z['epoch']) != epoch:
            raise SystemExit('The star cache belongs to another date')
        return z['direction'], z['vmag']


def build(world, stars, vmag, cameras):
    """The content of streaks.json."""
    cases = []
    for name in cameras:
        scenes = Scenes(world, name, stars, vmag, False); chosen, passes, lines = choose(scenes, stars, vmag); q = scenes.sensor
        for what, row in chosen.items():
            images, facts = pictures(scenes, row); count = facts['frames']
            cases.append(dict(facts, camera=name, case=what, passes=passes, line_passes=lines, images={kind: [base64.b64encode(png(show(q, kind, k, count, x))).decode() for k, x in enumerate(series)] for kind, series in images.items()}))
            print(f"{name} {what}: observer {facts['observer'] + 1}, {count} frames, streak {facts['rows'][facts['middle']]['streak_px']:.2f} px, step {facts['step_px']:.1f} px, range {facts['rows'][facts['middle']]['range_km']:.0f} km", flush=True)
    return dict(schema=SCHEMA, scenario_sha256=sha256_file(world.reader.path.parents[1]/'scenario.json'), seed=world.seed, noise=False, width=CROP[0], height=CROP[1], cases=cases)


def stills(world, stars, vmag, cameras, folder):
    """The same passes with noise, as separate files, and the camera's own five-frame sum where it has one."""
    for name in cameras:
        scenes = Scenes(world, name, stars, vmag, True); q = scenes.sensor; chosen, _, _ = choose(scenes, stars, vmag); batch = scenes.profile.get('frame_stack')
        for what, row in chosen.items():
            images, facts = pictures(scenes, row); k = facts['middle']
            for kind, picture in (('single', images['single'][k]), ('fixed', images['fixed'][-1]), ('stars', images['stars'][-1])):
                Image.fromarray(show(q, kind, k, facts['frames'], picture)).save(folder/f'{name}-{what}-{kind}.png')
            if batch:
                times = world.t[row] + (np.arange(batch['frames']) - (batch['frames'] - 1)/2)*batch['period_s']; images, facts = pictures(scenes, row, times); Image.fromarray(show(q, 'stars', 0, batch['frames'], images['stars'][-1])).save(folder/f'{name}-{what}-batch.png')


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); a.add_argument('--world', type=Path, required=True); a.add_argument('--stars', type=Path, required=True); a.add_argument('--output', type=Path, required=True)
    a.add_argument('--cameras', nargs='+', default=['star_tracker', 'star_tracker_new']); a.add_argument('--stills', action='store_true'); a.add_argument('--release', type=Path, help='release record of the lab job; only for sealed seeds'); a = a.parse_args(); world = World(a.world, a.release); stars, vmag = load_stars(a.stars, world.scenario['epoch_utc'])
    a.output.mkdir(parents=True); content = json.dumps(build(world, stars, vmag, a.cameras)); (a.output/'streaks.json').write_text(content, encoding='utf-8'); print(f'{a.output/"streaks.json"}: {len(content)/1e6:.1f} MB')
    if a.stills:
        stills(world, stars, vmag, a.cameras, a.output)


if __name__ == '__main__':
    main()
