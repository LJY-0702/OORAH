"""Image geometry check of a finished run (V2-16): do the targets appear where orbit and attitude say, at the right time?

    python -B Simulation/tools/verify_image_geometry.py --run DIR [--output DIR] [--workers N] [--reference DIR] [--catalogue hipparcos.fits]
    python -B Simulation/tools/verify_image_geometry.py --run DIR --write-reference DIR [--observer ID --target ID] [--reference-width 2048]

Theory: positions from native/trajectory.bin, attitude from the scenario (constant body rate), projection by docs 02 section 4.
All of it is written here again; nothing is imported from the renderer, the sensor scene or the ideal layer (only numpy, Pillow,
and the progress line of adapter/provenance.py).
Shared with the renderer: the scenario, the trajectory file and the file formats. An error in the orbit itself is not visible here.
Measurement: the stored PNG images. v1: centre of the target's mask pixels. Sensor mode: centre of the light in the 16-bit image;
the mask only says which spot belongs to which target. The measurement table gives the first and last visible frame.

v1 only: the mask shows the outline of the 3D model, whose middle is not the centre of mass that the orbit describes. The middle of
the outline is therefore also computed here, from the model file and the attitude, and the error is given with and without it.

Kinds of target: outline (at least 4 px wide), streak (narrower, moves at least 1 px during the exposure), point (the rest).
Stars: tools/image_geometry_stars.py checks the star field of some of the pictures against the Hipparcos catalogue.
Records: tools/image_geometry_passages.py computes every passage of every target through every camera, frame by frame, and
compares it with the measurement table; a frame that must show the target and does not needs a proven cause.
Limits (issue #67): point p99 <= 1 px, or the outline explains the rest; entry and exit within 1 frame, or a cause for every frame
in between; and, because half a pixel or one frame hides below 1 px, limits on the errors that all targets share (SHIFT_PX,
TIME_FRAMES, EDGE_PX). Targets, times, stars and streaks get separate verdicts, with "not measured" where there was nothing.
Every row of the table with pixels must be found in the stored images.
Writes geometry-report.json and geometry-report.md; older ones are first renamed to geometry-report.previous.*. Exit code 0: no limit is missed (parts may be unmeasured: read the verdicts);
1: a limit is missed; 2: cannot run.
"""
import argparse
import copy
from concurrent.futures import ProcessPoolExecutor
import json
import math
import os
from pathlib import Path
import struct
import sys
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter.provenance import progress  # noqa: E402
from tools import image_geometry_passages as passages, image_geometry_stars as stars  # noqa: E402

SCHEMA = 'bastion.geometry-report/1'
OUTLINE_PX, STREAK_PX, MIN_SNR = 4.0, 1.0, 5.0
P99_PX, EDGE_FRAMES, TABLE_IMAGE_PX = 1.0, 1, 1.0
SHIFT_PX, TIME_FRAMES, EDGE_PX = 0.25, 0.5, 0.5  # shared shift; shared delay; shared roll or scale, at the image edge
EARTH_A, EARTH_B = 6378137.0, 6356752.314245     # WGS84, polar axis = world Z
KINDS = dict(point='點狀', streak='有條紋', outline='有輪廓')
CAUSES = dict(size='目標或光斑有寬度，邊緣比中心先進或後出畫面', no_pixel='中心在畫面內，但外形沒有蓋到任何像素中心，所以沒畫到', filtered='那幾個影格的錄影被可定軌篩選刪除', hidden='被更近的物體擋住，或量測表記為沒有像素',
              limb='在地球邊緣，目標有寬度，露出的時間不同', unexplained='沒有原因')


class CannotCheck(Exception):
    pass


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


# ---------------------------------------------------------------- theory

def product(a, b):
    """Hamilton product of xyzw quaternions."""
    av, aw, bv, bw = a[..., :3], a[..., 3:], b[..., :3], b[..., 3:]
    return np.concatenate([aw*bv + bw*av + np.cross(av, bv), aw*bw - (av*bv).sum(-1, keepdims=True)], -1)


def rotate(q, v):
    t = 2*np.cross(q[..., :3], v); return v + q[..., 3:]*t + np.cross(q[..., :3], t)


def small_turn(vector):
    """Quaternion of a rotation vector (rad)."""
    a = np.linalg.norm(vector, axis=-1, keepdims=True); return np.concatenate([np.where(a > 0, np.sin(a/2)/np.where(a > 0, a, 1), .5)*vector, np.cos(a/2)], -1)


class Theory:
    """Where every target must appear. fault: a deliberate mistake (turn_deg, late, shift, swap), to see whether the check finds it."""

    def __init__(self, scenario, trajectory, fault=None):
        self.fault = fault or {}; self.fps = float(scenario['fps']); obs = scenario['observers']; self.n, self.m = len(scenario['objects']), len(obs)
        with open(trajectory, 'rb') as f:
            magic, version, count, self.count, self.step, self.duration = struct.unpack('<8sIIQdd', f.read(40))
        if magic != b'BSTTRJ02' or version != 2 or count != self.n + self.m + 2:
            raise CannotCheck(f'{trajectory} does not belong to this scenario (targets, observers, Sun, Moon in BSTTRJ02 format)')
        self.states = np.memmap(trajectory, '<f8', 'r', 40, (self.count, count, 6))

        def column(pick):
            return np.array([pick(o) for o in obs], float)
        if any(o['camera'].get('projection', 'pinhole') != 'pinhole' or o['camera']['pointing']['mode'] not in ('body_fixed', 'inertial_fixed') for o in obs):
            raise CannotCheck('only pinhole cameras fixed to the body or to the stars can be checked')
        self.size = column(lambda o: [o['camera']['width'], o['camera']['height']]); self.f = self.size[:, 0]/(2*np.tan(np.radians(column(lambda o: o['camera']['horizontal_fov_deg']))/2))
        unit = lambda q: q/np.linalg.norm(q, axis=1, keepdims=True)  # noqa: E731
        self.q0 = unit(column(lambda o: o['initial_state']['quaternion_body_to_world_xyzw'])); self.rate = column(lambda o: o['initial_state']['angular_velocity_body_rad_s'])
        self.mount = unit(column(lambda o: o['camera']['body_from_camera']['quaternion_xyzw'])); self.offset = column(lambda o: o['camera']['body_from_camera']['translation_m'])
        self.fixed = np.array([o['camera']['pointing']['mode'] == 'inertial_fixed' for o in obs])

    turn = staticmethod(rotate)

    def turned(self, degrees):
        """The same cameras, all turned by this angle about their horizontal axis."""
        other = copy.copy(self); other.fault = dict(turn_deg=degrees); return other

    def position(self, t, entity):
        """Cubic Hermite between the stored states, as docs 02 section 3 defines the world's motion."""
        i = np.clip(np.floor(t/self.step).astype(np.int64), 0, self.count - 2); x = (t/self.step - i)[..., None]
        a, b = np.asarray(self.states[i, entity]), np.asarray(self.states[i + 1, entity]); d = b[..., :3] - a[..., :3]; va, vb = a[..., 3:]*self.step, b[..., 3:]*self.step
        return a[..., :3] + x*(va + x*(3*d - 2*va - vb + x*(va + vb - 2*d)))

    def speed(self, t, entity):
        i = np.clip(np.floor(t/self.step).astype(np.int64), 0, self.count - 2); x = (t/self.step - i)[..., None]; a, b = np.asarray(self.states[i, entity]), np.asarray(self.states[i + 1, entity]); d = (b[..., :3] - a[..., :3])/self.step
        return a[..., 3:] + x*(6*d - 4*a[..., 3:] - 2*b[..., 3:] + 3*x*(a[..., 3:] + b[..., 3:] - 2*d))

    def camera(self, t, m):
        body = product(self.q0[m], small_turn(self.rate[m]*np.asarray(t)[..., None])); q = product(np.where(self.fixed[m][..., None], self.q0[m], body), self.mount[m])
        if 'turn_deg' in self.fault:
            q = product(q, np.broadcast_to(small_turn(np.radians(np.array([self.fault['turn_deg'], 0.0, 0.0]))), q.shape))
        return q, self.position(t, self.n + m) + rotate(body, self.offset[m])

    def view(self, t, m, n):
        """Pixel position, depth (m, negative behind the camera) and distance of target n for observer m at time t (arrays)."""
        t = np.asarray(t, float) + self.fault.get('late', 0)/self.fps; q, centre = self.camera(t, m); d = self.position(t, n) - centre
        c = rotate(q*[-1, -1, -1, 1], d); z = np.where(c[..., 2] > 0, c[..., 2], np.nan)  # camera axes: x right, y down, z forward
        u, v = self.f[m]*(c[..., 0]/z) + self.size[m, 0]/2, self.f[m]*(c[..., 1]/z) + self.size[m, 1]/2  # tan of the field angle times focal length
        if self.fault.get('swap'):
            u, v = v - self.size[m, 1]/2 + self.size[m, 0]/2, u - self.size[m, 0]/2 + self.size[m, 1]/2
        return u + self.fault.get('shift', 0), v + self.fault.get('shift', 0), c[..., 2], np.linalg.norm(d, axis=-1)

    def outside(self, u, v, m):
        """Pixels from the point to the image; 0 inside, infinite behind the camera."""
        d = np.hypot(np.maximum(0, np.maximum(-u, u - self.size[m, 0])), np.maximum(0, np.maximum(-v, v - self.size[m, 1]))); return np.where(np.isfinite(d), d, np.inf)

    def dark(self, t, m, n, radius=0.0):
        """(behind the Earth, in its shadow) of the target, or of its most favourable edge when radius is given."""
        stretch = np.array([1, 1, EARTH_A/EARTH_B]); _, c = self.camera(t, m); p = self.position(t, n); sun = self.position(t, np.full_like(n, self.n + self.m)); a, b = c*stretch, p*stretch
        k = np.clip(-(a*(b - a)).sum(-1)/np.maximum(((b - a)**2).sum(-1), 1e-9), 0, 1)[..., None]; near = np.linalg.norm(a + k*(b - a), axis=-1)
        s = sun/np.linalg.norm(sun, axis=-1, keepdims=True); along = (p*s).sum(-1); off = np.linalg.norm(p - along[..., None]*s, axis=-1)
        return near + radius < EARTH_A, (along < 0) & (off + radius < EARTH_A)

    def angle_arcsec(self, m, u, v, u2, v2):
        a, b = (np.stack([(x - self.size[m, 0]/2)/self.f[m], (y - self.size[m, 1]/2)/self.f[m], np.ones_like(x)], -1) for x, y in ((u, v), (u2, v2)))
        return np.degrees(np.arctan2(np.linalg.norm(np.cross(a, b), axis=-1), (a*b).sum(-1)))*3600


class Outline:
    """Mean of the pixels that a 3D model's outline covers: every triangle is projected and tested at the pixel centres, where Unreal's mask samples."""

    def __init__(self, package):
        model = load(package/'model.json'); raw = (package/model['asset']['file']).read_bytes(); size = struct.unpack_from('<I', raw, 12)[0]; head = json.loads(raw[20:20 + size]); data = raw[28 + size:]; triangles = []

        def array(i):
            a = head['accessors'][i]; v = head['bufferViews'][a['bufferView']]; kind = np.dtype({5121: '<u1', 5123: '<u2', 5125: '<u4', 5126: '<f4'}[a['componentType']]); n = {'SCALAR': 1, 'VEC3': 3}[a['type']]
            return np.ndarray((a['count'], n), kind, data, v.get('byteOffset', 0) + a.get('byteOffset', 0), (v.get('byteStride') or n*kind.itemsize, kind.itemsize))
        for part in head['meshes'][model['asset']['mesh_index']]['primitives']:
            if part.get('mode', 4) != 4:
                raise ValueError('only triangle meshes')
            at = array(part['attributes']['POSITION']).astype(float); triangles.append(at[array(part['indices'])[:, 0].astype(int)] if 'indices' in part else at)
        pose = model['body_from_asset']; corners = rotate(np.array(pose['quaternion_xyzw'], float), np.concatenate(triangles)) + pose['translation_m']
        self.points, index = np.unique(corners, axis=0, return_inverse=True); self.triangles = index.reshape(-1, 3); self.farthest = float(np.linalg.norm(self.points, axis=1).max())

    def pixels(self, *pose):
        """(columns, rows) of the covered pixels, also outside the image, and the middle of the corners for when there are none."""
        x = self.project(*pose); return (np.zeros(0), np.zeros(0), (math.nan, math.nan)) if x is None else (*self.fill(x), tuple(x.mean(0) + .5))

    def present(self, theory, state, scale, t, m, n):
        """0: covers no pixel centre of the image; 2: covers one, also when moved by up to SLACK_PX in any of 8 directions; 1: too close to tell.
        Small steps as well, because a thin part can lie between two larger ones."""
        x = self.project(theory, state, scale, t, m, n); w, h = theory.size[m]
        if x is None:
            return 1
        a, b, c = (x[self.triangles[:, i]] for i in range(3)); near = np.ceil(np.minimum(np.minimum(a, b), c) - passages.SLACK_PX) <= np.floor(np.maximum(np.maximum(a, b), c) + passages.SLACK_PX); near = x[self.triangles[near[:, 0] & near[:, 1]]]
        if not len(near):
            return 0
        corners, index = near.reshape(-1, 2), np.arange(3*len(near)).reshape(-1, 3); turns = np.arange(8)*math.pi/4; moves = [(0.0, 0.0)] + [(d*math.cos(a), d*math.sin(a)) for d in (.1*passages.SLACK_PX, .3*passages.SLACK_PX, passages.SLACK_PX) for a in turns]; hits = []
        for move in moves:
            a, b = self.fill(corners + np.array(move), index); count = int(((a >= 0) & (a < w) & (b >= 0) & (b < h)).sum()); hits.append(count > 0)
            if count >= 50:
                return 2  # so many pixels cannot all be lost by a shift of SLACK_PX
        return 2 if all(hits) else int(any(hits))

    def project(self, theory, state, scale, t, m, n):
        """Corners in pixels, shifted so that pixel centres are whole numbers; None when a part is behind the camera."""
        t, m, n = (np.array([x]) for x in (t, m, n)); q, centre = theory.camera(t, m); own = product(np.array([state['quaternion_body_to_world_xyzw']], float), small_turn(np.array([state['angular_velocity_body_rad_s']], float)*t[:, None]))
        axes = rotate(np.repeat(q*[-1, -1, -1, 1], 3, 0), rotate(np.repeat(own, 3, 0), np.eye(3)))  # the target's axes as the camera sees them
        c = self.points @ (axes*scale) + rotate(q*[-1, -1, -1, 1], theory.position(t, n) - centre)
        if c[:, 2].min() <= 0:
            return None
        return theory.f[m]*c[:, :2]/c[:, 2:] + theory.size[m]/2 - .5

    def fill(self, x, triangles=None):
        low, high = np.ceil(x.min(0)), np.floor(x.max(0)); w = int(max(high[0] - low[0], 0)) + 1
        t = self.triangles if triangles is None else triangles; one, two, three = (x[t[:, i]] - low for i in range(3)); a, b = np.maximum(np.ceil(np.minimum(np.minimum(one, two), three)), 0).astype(int), np.floor(np.maximum(np.maximum(one, two), three)).astype(int); k = (a[:, 0] <= b[:, 0]) & (a[:, 1] <= b[:, 1]); t, a, b = np.stack([one[k], two[k], three[k]], 1), a[k], b[k]  # most triangles lie between the centres
        columns = b[:, 0] - a[:, 0] + 1; count = columns*(b[:, 1] - a[:, 1] + 1); i = np.repeat(np.arange(len(t)), count); step = np.arange(len(i)) - np.repeat(np.cumsum(count) - count, count); p = np.stack([a[i, 0] + step % columns[i], a[i, 1] + step//columns[i]], 1)
        side = [(t[i, (e + 1) % 3] - t[i, e])[:, 0]*(p - t[i, e])[:, 1] - (t[i, (e + 1) % 3] - t[i, e])[:, 1]*(p - t[i, e])[:, 0] for e in range(3)]; hit = np.unique(p[(np.minimum.reduce(side) >= 0) | (np.maximum.reduce(side) <= 0)] @ [1, w])
        return low[0] + hit % w, low[1] + hit//w

    def middle(self, *pose):
        x, y, between = self.pixels(*pose); return (x.mean() + .5, y.mean() + .5) if len(x) else between


# ---------------------------------------------------------------- measurement

def grown(a, steps):
    for _ in range(steps):
        b = a.copy(); b[1:] |= a[:-1]; b[:-1] |= a[1:]; b[:, 1:] |= a[:, :-1]; b[:, :-1] |= a[:, 1:]; a = b
    return a


FIELDS = 'observer frame target pixels u v touches snr clipped crowded length angle length_sd'.split()


def light_position(image, mask, label, box, sensor):
    """Centre, signal to noise and elongation of one target's light in a linear image. Uses no theory."""
    pad = 8; h, w = mask.shape; y0, y1, x0, x1 = max(0, box[1] - pad), min(h, box[3] + pad), max(0, box[0] - pad), min(w, box[2] + pad)
    part, labels = image[y0:y1, x0:x1].astype(float), mask[y0:y1, x0:x1]; own = grown(labels == label, 3); other = grown((labels > 0) & (labels != label), 3)
    around = ~own & ~other; ring = part[around] if around.any() else np.zeros(1); level = float(np.median(ring)); noise = max(1.4826*float(np.median(np.abs(ring - level))), .3)
    y, x = np.indices(part.shape); y, x = y + y0 + .5, x + x0 + .5; light = part - level; a = np.where(own, light, 0); total = a.sum(); s = sensor['sigma'] + .3
    clipped = bool((part[labels == label] >= sensor['top']).any()); bad = dict(u=math.nan, v=math.nan, snr=0.0, clipped=clipped, crowded=bool((own & other).any()), length=math.nan, angle=math.nan, length_sd=math.nan)
    if total <= 0:
        return bad
    snr = total/(noise*math.sqrt(own.sum())); start = labels == label; u, v = x[start].mean(), y[start].mean(); compact = max(box[2] - box[0], box[3] - box[1]) <= 6*sensor['sigma'] + 2
    if compact:  # weights that follow the spot: noise far from it hardly counts
        for _ in range(60):
            weight = np.exp(-((x - u)**2 + (y - v)**2)/(2*s*s)); hit = (weight*light).sum()
            if hit <= 0:
                return bad
            du, dv = 2*(weight*light*(x - u)).sum()/hit, 2*(weight*light*(y - v)).sum()/hit; u, v = u + du, v + dv
            if not (box[0] - 3 < u < box[2] + 3 and box[1] - 3 < v < box[3] + 3):
                return bad
            if abs(du) + abs(dv) < 1e-4:
                break
        snr = hit/(noise*math.sqrt((weight**2).sum()))
    cu, cv = (a*x).sum()/total, (a*y).sum()/total; dx, dy = x - cu, y - cv; xx, yy, xy = ((a*k).sum()/total for k in (dx*dx, dy*dy, dx*dy))
    spread = math.hypot(xx - yy, 2*xy); length = math.sqrt(12*spread); sd = 6/max(length, .3)*noise*math.sqrt(((dx*dx - dy*dy)[own]**2).sum())/total  # uniform motion adds length^2/12 to the variance along it
    return dict(bad, u=u if compact else cu, v=v if compact else cv, snr=snr, length=length, angle=math.degrees(.5*math.atan2(2*xy, xx - yy)), length_sd=sd)


def measure(task):
    """All targets of one stored frame."""
    observer, frame, mask_file, sensor_file, sensor = task; rgb = np.asarray(Image.open(mask_file)); mask = rgb if rgb.ndim == 2 else rgb[..., 0].astype(np.uint16) + 256*rgb[..., 1].astype(np.uint16)
    ys, xs = np.nonzero(mask); labels = mask[ys, xs]; out = []; image = np.asarray(Image.open(sensor_file)) if sensor_file and len(ys) else None
    for label in np.unique(labels):
        k = labels == label; x, y = xs[k], ys[k]; box = (int(x.min()), int(y.min()), int(x.max()) + 1, int(y.max()) + 1); room = 0 if image is None else 4
        row = dict(observer=observer, frame=frame, target=int(label), pixels=len(x), u=x.mean() + .5, v=y.mean() + .5, snr=math.inf, clipped=False, crowded=False, length=math.nan, angle=math.nan, length_sd=math.nan,
                   touches=box[0] < room + (image is None) or box[1] < room + (image is None) or box[2] > mask.shape[1] - room - (image is None) or box[3] > mask.shape[0] - room - (image is None))
        if image is not None:
            row.update(light_position(image, mask, label, box, sensor))
        out.append([float(row[k]) for k in FIELDS])
    return out


def run_all(work, tasks, workers, text, quiet):
    """work(task) for every task, in order, in one or more processes; the lists they return are joined."""
    rows = []; pool = ProcessPoolExecutor(workers) if workers > 1 and len(tasks) > 2 else None
    try:
        for i, found in enumerate((pool.map(work, tasks, chunksize=max(1, min(16, len(tasks)//(8*workers)))) if pool else map(work, tasks)), 1):
            rows.extend(found)
            if not quiet:
                progress(text, i, len(tasks))
    finally:
        if pool:
            pool.shutdown(cancel_futures=True)
    return rows


def measure_run(tasks, workers, quiet):
    a = np.array(run_all(measure, tasks, workers, '讀影像', quiet), float).reshape(-1, len(FIELDS))
    return {k: a[:, i].astype(int) if k in ('observer', 'frame', 'target', 'pixels') else a[:, i].astype(bool) if k in ('touches', 'clipped', 'crowded') else a[:, i] for i, k in enumerate(FIELDS)}


# ---------------------------------------------------------------- one run

class Run:
    def __init__(self, folder):
        self.folder = folder = Path(folder).resolve(); need = [folder/p for p in ('scenario.json', 'native/trajectory.bin', 'native/world.json', 'capture/manifest.json', 'capture/measurements/index.json')]
        missing = [str(p) for p in need if not p.is_file()]
        if missing:
            raise CannotCheck('not a finished run with images; missing: ' + ', '.join(missing))
        self.scenario, self.world, self.capture = load(need[0]), load(need[2]), load(need[3]); self.trajectory = need[1]; self.ids = [o['observer_id'] for o in self.scenario['observers']]
        if self.capture.get('status', 'completed') != 'completed':
            raise CannotCheck(f"the run is not finished (status {self.capture['status']}); resume it first")
        self.theory = Theory(self.scenario, self.trajectory); objects = self.scenario['objects']; self.names = [o['instance_id'] for o in objects]
        self.total = round(min(self.world.get('run_duration_s', self.theory.duration), self.theory.duration)*self.theory.fps); self.pad = self.capture.get('padding_frames') or 5
        motion = self.world['motion']; self.width_m = np.array([2*motion[i]['radius_m'] for i in range(len(objects))]); self.outlines = {}
        self.sensor = None; file = folder/'native/sensor.json'
        if file.is_file():
            info = load(file); s = info['settings']; self.sensor = dict(sigma=s['blur_sigma_px'], top=2**s['bit_depth'] - 1, gain=s['electrons_per_count'], zero_e=info.get('electrons_of_mag_0', 0.0), exposure_s=info['exposure_s'], hand_over_px=s['hand_over_px'])
        self.table = self.read_table()

    def outline(self, model):
        if model not in self.outlines:
            try:
                self.outlines[model] = Outline(self.folder/f'native/packages/{model}')
            except (OSError, KeyError, ValueError, TypeError):  # no model file, or a mesh this small reader does not know: the report gives the plain error only
                self.outlines[model] = None
        return self.outlines[model]

    def farthest(self):
        """Twice the distance (m) from each target's centre of mass to its farthest point: from the 3D model in v1 runs, where one need not be centred."""
        out = self.width_m.copy()
        for i, o in enumerate(self.scenario['objects'] if self.sensor is None else ()):
            shape = self.outline(o.get('model_id'))
            if shape:
                out[i] = 2*shape.farthest*self.world['motion'][i].get('scale', 1.0)
        return out

    def read_table(self):
        folder = self.folder/'capture/measurements'; index = load(folder/'index.json'); parts = [np.load(folder/f'measurements-{i:06d}.npz') for i in range(1, index['chunks'] + 1)]
        t = {k: np.concatenate([p[k] for p in parts]) if parts else np.zeros(0, int) for k in ('observer', 'frame', 'target', 'u', 'v', 'pixels', 'aux_pixels', 'brightness')}
        t['observer'] = np.array([self.ids.index(name) for name in index['observers']] or [0])[t['observer'].astype(int)] if len(t['frame']) else t['observer']; return t

    def tasks(self):
        found, lost = {}, 0
        for e in self.capture['events']:
            parts = Path(e['directory'].replace('\\', '/')).parts[-2:]; folder = self.folder/'capture/rendered/fleet/events'/parts[0]/parts[1]
            for f in e['frames']:
                file = folder/f['instance_mask']; image = folder/f['sensor'] if f.get('sensor') else None
                if not file.is_file() or image is not None and not image.is_file():
                    lost += 1; continue
                found.setdefault((self.ids.index(e['observer_id']), f['world_frame_index']), (str(file), str(image) if image else None))
        return [(o, f, *files, self.sensor) for (o, f), files in sorted(found.items())], lost

    def star_tasks(self, most):
        """Pictures for the star check, spread over all recordings."""
        found = {}
        for e in self.capture['events']:
            parts = Path(e['directory'].replace('\\', '/')).parts[-2:]; folder = self.folder/'capture/rendered/fleet/events'/parts[0]/parts[1]
            for f in e['frames']:
                image = f.get('sensor') if self.sensor else f.get('rgb')
                if image and (folder/image).is_file() and (folder/f['instance_mask']).is_file():
                    found[self.ids.index(e['observer_id']), f['world_frame_index']] = (str(folder/f['instance_mask']), str(folder/image))
        keys = sorted(found); keys = [keys[i] for i in sorted(set(np.linspace(0, len(keys) - 1, min(most, len(keys))).round().astype(int).tolist()))] if keys else []; return [(o, f, *found[o, f], self.sensor) for o, f in keys]

    def key(self, observer, frame, target):
        return (np.asarray(observer, np.int64)*(self.total + 1) + frame)*(len(self.names) + 1) + target


def predict(run, theory, r):
    """Theory for every measured row: position, velocity (px/frame), width and motion during the exposure (px)."""
    t, m, n = r['frame']/theory.fps, r['observer'], r['target'] - 1; u, v, z, distance = theory.view(t, m, n); half = run.sensor['exposure_s']/2 if run.sensor else 0.0
    a, b = theory.view(t - half, m, n), theory.view(t + half, m, n); dt = .5/theory.fps; c, d = theory.view(t - dt, m, n), theory.view(t + dt, m, n)
    return dict(u=u, v=v, distance=distance, width=run.width_m[n]/distance*theory.f[m], streak=np.hypot(b[0] - a[0], b[1] - a[1]), streak_angle=np.degrees(np.arctan2(b[1] - a[1], b[0] - a[0])), speed_u=d[0] - c[0], speed_v=d[1] - c[1])


OPEN = {}


def outline_middles(task):
    """Middle of the outline (u, v) for rows of one run; NaN where it is unknown."""
    folder, rows = task; run = OPEN.get(folder) or OPEN.setdefault(folder, Run(folder)); out = []
    for frame, m, n in rows:
        o = run.scenario['objects'][n]; shape = run.outline(o.get('model_id')); out.append(shape.middle(run.theory, o['initial_state'], run.world['motion'][n].get('scale', 1.0), frame/run.theory.fps, m, n) if shape else (math.nan, math.nan))
    return out


def outline_presence(task):
    """For rows of one run: does the model cover a pixel centre (see Outline.present)? -1: no model."""
    folder, rows = task; run = OPEN.get(folder) or OPEN.setdefault(folder, Run(folder)); out = []
    for frame, m, n in rows:
        o = run.scenario['objects'][n]; shape = run.outline(o.get('model_id')); out.append(shape.present(run.theory, o['initial_state'], run.world['motion'][n].get('scale', 1.0), frame/run.theory.fps, m, n) if shape else -1)
    return out


def outline_offset(run, r, p, workers, quiet):
    """Middle of the outline minus centre of mass (px) for every row; 0 where it does not apply (sensor images) or is unknown."""
    rows = np.stack([r['frame'], r['observer'], r['target'] - 1], 1).tolist()
    if run.sensor is not None or not rows:
        return np.zeros((2, len(rows))), np.zeros(len(rows), bool)
    tasks = [(str(run.folder), rows[i:i + 50]) for i in range(0, len(rows), 50)]; found = run_all(outline_middles, tasks, workers if len(rows) > 200 else 0, '算外形', quiet)
    OPEN.clear(); d = np.array(found, float).T - [p['u'], p['v']]; known = np.isfinite(d).all(0); return np.where(known, d, 0), known


def percentiles(values, arcsec):
    v = np.asarray(values)
    return dict(count=len(v), **{f'{n}_px': round(float(x), 4) for n, x in zip(('median', 'p95', 'p99', 'max'), [*np.percentile(v, [50, 95, 99]), v.max()])},
                **{f'{n}_arcsec': round(float(x), 1) for n, x in zip(('median', 'p95', 'p99'), np.percentile(arcsec, [50, 95, 99]))}) if len(v) else dict(count=0)


def systematic(theory, r, p, ok):
    """Least squares over all targets: error = shift + delay*velocity + roll and scale about the image centre. Uncertainty from the scatter between tracks."""
    k = np.flatnonzero(ok & np.isfinite(p['speed_u'])); names = ('shift_u_px', 'shift_v_px', 'time_frames', 'roll_px', 'scale_px')
    if len(k) < 5:
        return None
    m = r['observer'][k]; half = theory.size[m, 0]/2; x, y = (p['u'][k] - theory.size[m, 0]/2)/half, (p['v'][k] - theory.size[m, 1]/2)/half; one, zero = np.ones(len(k)), np.zeros(len(k))
    weight = 1/np.hypot(.3, np.where(p['shaped'][k], .01, .1)*p['width'][k]); a = np.concatenate([np.stack([one, zero, p['speed_u'][k], -y, x], 1), np.stack([zero, one, p['speed_v'][k], x, y], 1)])*np.tile(weight, 2)[:, None]
    b = np.concatenate([r['u'][k] - p['u'][k] - p['shape_u'][k], r['v'][k] - p['v'][k] - p['shape_v'][k]])*np.tile(weight, 2); scale = np.linalg.norm(a, axis=0); scale[scale == 0] = 1; inverse = np.linalg.pinv((a/scale).T @ (a/scale), rcond=1e-9)
    value = inverse @ ((a/scale).T @ b); rest = b - (a/scale) @ value
    for _ in range(5):  # a few wild rows must not decide
        w = 1/np.maximum(1, np.abs(rest)/max(1e-6, 2.5*1.4826*np.median(np.abs(rest)))); wa = (a/scale)*w[:, None]; inverse = np.linalg.pinv(wa.T @ (a/scale), rcond=1e-9); value = inverse @ (wa.T @ b); rest = b - (a/scale) @ value
    track = np.tile(r['observer'][k]*(len(theory.states[0]) + 1) + r['target'][k], 2); wa = (a/scale)*(w*rest)[:, None]; groups = np.unique(track, return_inverse=True)[1]; g = np.zeros((groups.max() + 1, 5)); np.add.at(g, groups, wa)
    few = len(g)/max(1, len(g) - 1); cluster = inverse @ (g.T @ g) @ inverse*few; plain = inverse*(w*rest**2).sum()/max(1, len(b) - 5); sd = np.sqrt(np.maximum(np.diag(cluster), np.diag(plain)))/scale; value = value/scale
    seen = np.abs(np.diag(inverse)) > 0; return {n: (float(value[i]), float(sd[i]) if seen[i] else math.inf) for i, n in enumerate(names)} | dict(tracks=len(g), rows=len(k))


def shaped_error(r, p):
    return np.hypot(r['u'] - p['u'] - p['shape_u'], r['v'] - p['v'] - p['shape_v'])


def judge(theory, r, p, good, kind):
    """Names of the missed position limits."""
    error = np.hypot(r['u'] - p['u'], r['v'] - p['v']); rest = shaped_error(r, p); failed = []; point = good & (kind == 'point')
    if point.any() and not np.percentile(np.nan_to_num(rest[point], nan=1e9), 99) <= P99_PX:
        failed.append('point_p99')
    if (good & ~(error <= np.maximum(p['width'], 0)/2 + p['streak']/2 + 1.5)).any() and np.mean(~(error[good] <= p['width'][good]/2 + p['streak'][good]/2 + 1.5)) > .01:
        failed.append('outside_target')  # the centre of a silhouette lies within the target's bounding circle
    fit = systematic(theory, r, p, good)
    if fit:
        over = lambda name, limit: abs(fit[name][0]) > max(limit, 3*fit[name][1])  # noqa: E731
        failed += ['shift']*(over('shift_u_px', SHIFT_PX) or over('shift_v_px', SHIFT_PX)) + ['time']*over('time_frames', TIME_FRAMES) + ['roll']*over('roll_px', EDGE_PX) + ['scale']*over('scale_px', EDGE_PX)
    if failed:
        m = r['observer']; u2, v2 = p['v'] - theory.size[m, 1]/2 + theory.size[m, 0]/2, p['u'] - theory.size[m, 0]/2 + theory.size[m, 1]/2; other = np.hypot(r['u'] - u2, r['v'] - v2)
        if np.nanmedian(other[good]) < .2*np.nanmedian(error[good]) and np.nanmedian(error[good]) > 2:
            failed.insert(0, 'swapped')
    return failed, fit


def classify(run, r, p):
    kind = np.where(p['width'] >= OUTLINE_PX, 'outline', np.where(p['streak'] >= STREAK_PX, 'streak', 'point'))
    if run.sensor is None:
        return kind, np.full(len(kind), 'unreal')
    a, b = run.sensor['hand_over_px']; return kind, np.where(p['width'] <= a, 'python', np.where(p['width'] >= b, 'unreal', 'mixed'))


def beside_star(run, r, flux):
    """A catalogue star with more than 2 % of the target's light within 6 px of the measured spot: the spot is then not the target alone."""
    out = np.zeros(len(flux), bool); file = run.folder/'native/sensor-stars.npz'
    if run.sensor is None or not file.is_file():
        return out
    th = run.theory
    with np.load(file) as z:
        stars, light = z['direction'].astype(float).reshape(-1, 3), run.sensor['zero_e']*10**(-.4*z['vmag'].astype(float))
    order = np.argsort(-light); stars, light = stars[order], light[order]
    for i in np.flatnonzero(np.isfinite(r['u'])):
        m = r['observer'][i:i + 1]; f, (w, h) = th.f[m][0], th.size[m][0]; ray = np.array([[(r['u'][i] - w/2)/f, (r['v'][i] - h/2)/f, 1.0]]); q, _ = th.camera(r['frame'][i:i + 1]/th.fps, m)
        k = int(np.searchsorted(-light, -.02*max(flux[i], 0))); out[i] = k and (stars[:k] @ rotate(q, ray/np.linalg.norm(ray))[0]).max() > math.cos(6/f)
    return out


def usable(run, r):
    """Rows whose position can be measured, and why the others cannot."""
    t = run.table; order = np.argsort(run.key(t['observer'], t['frame'], t['target'])); keys = run.key(t['observer'], t['frame'], t['target'])[order]; mine = run.key(r['observer'], r['frame'], r['target'])
    at = np.minimum(np.searchsorted(keys, mine), max(0, len(keys) - 1)); known = keys[at] == mine if len(keys) else np.zeros(len(mine), bool); row = order[at] if len(keys) else at
    covered = known & (t['aux_pixels'][row] > r['pixels']) if len(keys) and run.sensor is None else np.zeros(len(mine), bool)
    left = np.ones(len(mine), bool); reasons = {}
    for name, bad in dict(touches_image_edge=r['touches'], partly_hidden=covered, two_targets_overlap=r['crowded'], beside_star=beside_star(run, r, np.where(known, t['brightness'][row], 0) if len(keys) else np.zeros(len(mine))), saturated=r['clipped'], too_faint=~(r['snr'] >= MIN_SNR) | ~np.isfinite(r['u'])).items():
        reasons[name] = int((left & bad).sum()); left &= ~bad
    compared = known & (np.ones(len(mine), bool) if run.sensor is None else left) & np.isfinite(r['u']) & np.isfinite(r['v'])
    drift = np.hypot(t['u'][row[compared]] - r['u'][compared], t['v'][row[compared]] - r['v'][compared]) if len(keys) and compared.any() else np.zeros(0)
    drift = drift[np.isfinite(drift)]
    return left, reasons, dict(rows_in_table=int((t['pixels'] > 0).sum()), rows_in_images=len(mine), rows_compared=int(len(drift)), largest_difference_px=round(float(drift.max()), 6) if len(drift) else None, limit_px=TABLE_IMAGE_PX)


def absent(run, r, tasks):
    """Rows of the measurement table with pixels whose target is not in the stored images. The unclear filter moves recordings away but
    keeps their rows: a row is excused when its frame lies in such a recording and in no kept one."""
    t = run.table; k = np.flatnonzero((t['pixels'] > 0) & ~np.isin(run.key(t['observer'], t['frame'], t['target']), run.key(r['observer'], r['frame'], r['target']))); moved = set()
    for e in run.capture.get('unclear_rejected') or []:
        frames = [f['world_frame_index'] for f in e.get('frames') or []] or range(e['first_visible_world_frame'], e['last_visible_world_frame'] + 1); moved.update((run.ids.index(e['observer_id']), f) for f in frames)
    moved -= {(o, f) for o, f, *_ in tasks}; excused = np.array([(int(t['observer'][i]), int(t['frame'][i])) in moved for i in k], bool); k, gone = k[excused], k[~excused]
    return dict(rows_not_in_images=len(gone), rows_in_unclear_recordings=len(k), not_in_images_examples=[dict(observer=run.ids[int(t['observer'][i])], target=run.names[int(t['target'][i]) - 1], frame=int(t['frame'][i])) for i in gone[:10]])


def set_aside(folder):
    """Rename the reports of an earlier check, so that a check that stops half-way leaves none that looks like its own."""
    for kind in ('json', 'md'):
        old = Path(folder)/f'geometry-report.{kind}'
        if old.is_file():
            os.replace(old, old.with_name(f'geometry-report.previous.{kind}'))


def check_run(folder, workers=0, quiet=False, output=None, reference=None, catalogue=None, star_frames=40):
    run = Run(folder); theory = run.theory; tasks, lost = run.tasks(); r = measure_run(tasks, workers, quiet); report = dict(schema=SCHEMA, run=str(run.folder), scenario_id=run.scenario.get('scenario_id'), image_format='sensor' if run.sensor else 'v1',
        cameras=[dict(width=int(w), height=int(h), horizontal_fov_deg=float(a), fps=theory.fps, exposure_s=run.sensor['exposure_s'] if run.sensor else 0.0, arcsec_per_pixel=round(math.degrees(1/f)*3600, 2)) for w, h, a, f in sorted({(*theory.size[i], o['camera']['horizontal_fov_deg'], theory.f[i]) for i, o in enumerate(run.scenario['observers'])})],
        simulated_s=run.total/theory.fps, frames_read=len(tasks), frames_missing=lost, limits=dict(point_p99_px=P99_PX, entry_exit_frames=EDGE_FRAMES, shift_px=SHIFT_PX, time_frames=TIME_FRAMES, roll_scale_px_at_edge=EDGE_PX, min_snr=MIN_SNR, table_image_px=TABLE_IMAGE_PX))
    p = predict(run, theory, r); (su, sv), known = outline_offset(run, r, p, workers, quiet); shape = dict(shape_u=su, shape_v=sv, shaped=known); p.update(shape); kind, drawn = classify(run, r, p); good, reasons, same = usable(run, r); error = np.hypot(r['u'] - p['u'], r['v'] - p['v']); rest = shaped_error(r, p); angle = theory.angle_arcsec(r['observer'], r['u'], r['v'], p['u'], p['v']); same.update(absent(run, r, tasks)); report.update(not_measured=reasons, table_against_images=same)
    failed, fit = judge(theory, r, p, good, kind)
    if lost > 0:
        failed.append('missing_images')
    if same['rows_not_in_images']:
        failed.append('not_in_images')
    if same['largest_difference_px'] is not None and same['largest_difference_px'] > TABLE_IMAGE_PX:
        failed.append('table_mismatch')
    report['position'] = {k: percentiles(error[good & (kind == k)], angle[good & (kind == k)]) for k in KINDS if (kind == k).any()}
    report['position_by_drawing'] = {f'{k}/{d}': percentiles(error[x], angle[x]) for k in KINDS for d in ('unreal', 'mixed', 'python') if (x := good & (kind == k) & (drawn == d)).any()}
    report['position_from_outline_middle'] = {k: percentiles(rest[x], theory.angle_arcsec(r['observer'], r['u'], r['v'], p['u'] + su, p['v'] + sv)[x]) for k in KINDS if (x := good & known & (kind == k)).any()}
    report['same_middle_as_model'] = dict(count=int((good & known).sum()), identical=int((rest[good & known] < 1e-6).sum())) if (good & known).any() else None
    x = good & (kind == 'outline'); report['outline_error_of_width'] = {f'{a}{n}': round(float(np.percentile(e[y]/p['width'][y], q)), 4) for a, e, y in (('', error, x), ('from_outline_middle_', rest, x & known)) if y.any() for n, q in (('median', 50), ('p99', 99))} if x.any() else None
    report['systematic'] = dict(shift_px=None, time_frames=None) if not fit else dict(shift_px=[round(fit['shift_u_px'][0], 4), round(fit['shift_v_px'][0], 4)], time_frames=round(fit['time_frames'][0], 4), roll_px_at_edge=round(fit['roll_px'][0], 4), scale_px_at_edge=round(fit['scale_px'][0], 4),
        uncertainty={k: round(v[1], 4) if math.isfinite(v[1]) else None for k, v in fit.items() if isinstance(v, tuple)}, tracks=fit['tracks'], rows=fit['rows'])
    k = good & (p['streak'] >= STREAK_PX) & (kind != 'outline') & (r['length_sd'] <= .5) if run.sensor else np.zeros(len(good), bool); report['streak'] = streaks(r, p, k) if k.any() else dict(count=0, note='這次沒有可量的條紋' if run.sensor else 'v1 影像沒有曝光中的移動，沒有條紋')
    if run.sensor:
        report['streak']['wide_not_measured'] = int(((kind == 'outline') & (p['streak'] >= STREAK_PX)).sum())

    def presence(wanted):
        found = run_all(outline_presence, [(str(run.folder), wanted[i:i + 50]) for i in range(0, len(wanted), 50)], workers if len(wanted) > 200 else 0, '逐影格投影 3D 模型', quiet); OPEN.clear(); return found
    every = passages.scan(run, None if quiet else progress, presence); stray = passages.compare(run, every); rows = passages.crossings(run, every); report['passages'] = passages.summary(run, every, stray)
    report['edges'] = edge_summary([e for e in rows if e['type'] == 'edge'], theory.fps); report['appearances'] = edge_summary([e for e in rows if e['type'] != 'edge'], theory.fps); report['crossings'] = rows; report['largest_differences'] = sorted((x for x in rows if abs(x['frames']) > EDGE_FRAMES), key=lambda x: -abs(x['frames']))[:8]
    if report['passages']['passages_with_unexplained'] or stray or any(e.get('cause') == 'unexplained' for e in rows):
        failed.append('records')
    worst = np.flatnonzero(good & (kind != 'outline')); worst = worst[np.argsort(-np.nan_to_num(error[worst], nan=1e9))][:10]
    report['worst'] = [dict(observer=run.ids[r['observer'][i]], target=run.names[r['target'][i] - 1], frame=int(r['frame'][i]), kind=str(kind[i]), error_px=round(float(error[i]), 3), error_from_outline_middle_px=round(float(rest[i]), 3) if known[i] else None, width_px=round(float(p['width'][i]), 2), snr=None if math.isinf(r['snr'][i]) else round(float(r['snr'][i]), 1)) for i in worst]
    report['sensitivity'] = []
    if good.any():
        for name, fault in dict(attitude_0_1_deg=dict(turn_deg=.1), one_frame=dict(late=1), half_pixel=dict(shift=.5), swapped_axes=dict(swap=True)).items():
            wrong = Theory(run.scenario, run.trajectory, fault); q = predict(run, wrong, r) | shape; size = float(np.nanmedian(np.hypot(q['u'] - p['u'], q['v'] - p['v'])[good])); found = judge(wrong, r, q, good, kind)[0]
            report['sensitivity'].append(dict(name=name, size_px=round(size, 3) if math.isfinite(size) else None, caught=bool(set(found) - set(failed)), by=found))
    if reference:
        report['reference'] = against_reference(run, r, p, good, kind, drawn, reference, workers, quiet)
        failed += ['reference']*(report['reference']['status'] == 'failed')
    report['examples'] = examples(run, r, p, good, known); report['stars'], missed = stars.check(run, run_all(stars.spots, run.star_tasks(star_frames), workers, '找星點', quiet), catalogue or ROOT/'.setup-cache/environment-assets/hipparcos.fits', dict(p99=P99_PX, shift=SHIFT_PX, edge=EDGE_PX)); failed += missed
    d = report['position'].get('point', {}); point = 'no_points' if not d.get('count') else 'missed' if 'point_p99' in failed else 'met' if d['p99_px'] <= P99_PX else 'met_except_explained'
    k, q = report['streak'], report['stars']; part = lambda names, count, explained=False: dict(verdict='failed' if set(names) & set(failed) else 'not_measured' if not count else 'explained' if explained else 'passed', count=count)  # noqa: E731
    parts = dict(targets=part([x for x in FAIL_TEXT if x != 'records' and not x.startswith('stars')], int(good.sum()), point == 'met_except_explained'), times=part(['records'], report['passages']['expected'], bool(report['edges']['explained'] or report['appearances']['explained'] or report['passages']['frames_must'] > report['passages']['frames_must_seen'])), stars=part([x for x in FAIL_TEXT if x.startswith('stars')], q.get('matched', 0) if q['status'] == 'checked' else 0),
                 streaks=dict(verdict='no_motion_blur' if run.sensor is None else 'listed' if k['count'] else 'not_measured', count=k['count']))
    missing = [x for x in ('targets', 'times', 'stars') if parts[x]['verdict'] == 'not_measured']; report['verdict'] = dict(status='failed' if failed else 'incomplete' if missing else 'explained' if 'explained' in (parts['targets']['verdict'], parts['times']['verdict']) else 'passed', failed=failed, not_measured=missing, parts=parts, point_p99=point)
    target = Path(output or run.folder); target.mkdir(parents=True, exist_ok=True)
    (target/'geometry-report.md').write_text(markdown(report), encoding='utf-8'); (target/'geometry-report.json').write_text(json.dumps(report, indent=1, ensure_ascii=False) + '\n', encoding='utf-8'); return report


def examples(run, r, p, good, known):
    """Three targets with every number that is needed to repeat the calculation by hand: near the centre, an edge and a corner of the image."""
    k = np.flatnonzero(good); th = run.theory; out = []
    if not len(k):
        return out
    half = th.size[r['observer'][k]]/2; x, y = np.abs(r['u'][k]/half[:, 0] - 1), np.abs(r['v'][k]/half[:, 1] - 1)  # 0 centre, 1 border
    for place, distance in (('center', np.hypot(x, y)), ('edge', np.hypot(1 - np.maximum(x, y), np.minimum(x, y))), ('corner', np.hypot(1 - x, 1 - y))):
        i = k[distance.argmin()]; m, n, t = (np.array([a]) for a in (r['observer'][i], r['target'][i] - 1, r['frame'][i]/th.fps)); q, eye = th.camera(t, m); there = th.position(t, n)[0]; o = run.scenario['observers'][m[0]]
        out.append(dict(place=place, observer=run.ids[m[0]], target=run.names[n[0]], frame=int(r['frame'][i]), time_s=round(float(t[0]), 4), eye_m=[round(float(a), 3) for a in eye[0]], target_m=[round(float(a), 3) for a in there], axes=[[round(float(a), 7) for a in rotate(q[0], np.eye(3)[c])] for c in range(3)], start_xyzw=o['initial_state']['quaternion_body_to_world_xyzw'], rate_rad_s=o['initial_state']['angular_velocity_body_rad_s'], mount_xyzw=o['camera']['body_from_camera']['quaternion_xyzw'], turns=not bool(th.fixed[m[0]]),
                        size=th.size[m[0]].astype(int).tolist(), fov_deg=o['camera']['horizontal_fov_deg'], calculated=[round(float(p[a][i]), 3) for a in 'uv'], outline_middle=[round(float(p[a][i] + p['shape_' + a][i]), 3) for a in 'uv'] if known[i] else None, measured=[round(float(r[a][i]), 3) for a in 'uv']))
    return out


def streaks(r, p, k):
    e = r['length'][k] - p['streak'][k]; a = np.abs((r['angle'][k] - p['streak_angle'][k] + 90) % 180 - 90)
    return dict(count=int(k.sum()), median_theory_px=round(float(np.median(p['streak'][k])), 3), max_theory_px=round(float(p['streak'][k].max()), 3), median_error_px=round(float(np.median(e)), 4), p95_abs_error_px=round(float(np.percentile(np.abs(e), 95)), 4),
                p99_abs_error_px=round(float(np.percentile(np.abs(e), 99)), 4), median_angle_deg=round(float(np.median(a)), 3), p95_angle_deg=round(float(np.percentile(a, 95)), 3))


def edge_summary(rows, fps):
    d = np.array([abs(e['frames']) for e in rows]); late = [e for e in rows if abs(e['frames']) > EDGE_FRAMES]; causes = {}
    for e in late:
        causes[e['cause']] = causes.get(e['cause'], 0) + 1
    unc = sum(e.get('between', {}).get('borderline', 0) for e in late); unc_n = sum(1 for e in late if e.get('between', {}).get('borderline', 0) > 0)
    certain = sum(1 for e in late if e.get('cause') != 'unexplained' and e.get('between', {}).get('borderline', 0) == 0)
    s = [abs(e['seconds']) for e in rows if 'seconds' in e]
    return dict(count=len(rows), within_1_frame=len(rows) - len(late), explained=len(late) - causes.get('unexplained', 0), explained_certain=certain, with_undecidable=unc_n, undecidable_frames=unc, unexplained=causes.get('unexplained', 0), causes=causes, median_abs_frames=float(np.median(d)) if len(d) else None,
                p95_abs_frames=float(np.percentile(d, 95)) if len(d) else None, max_abs_frames=int(d.max()) if len(d) else None, median_abs_s=round(float(np.median(s)), 4) if s else None, max_abs_s=round(float(max(s)), 4) if s else None, frame_s=round(1/fps, 4))


# ---------------------------------------------------------------- Unreal reference with more pixels

def against_reference(run, r, p, good, kind, drawn, folder, workers, quiet):
    """Same observer, target and moment in another run that Unreal drew alone, usually with more pixels: both images on one scale."""
    ref = Run(folder); th = run.theory
    if ref.sensor is not None:
        raise CannotCheck('the reference must be a v1 run: there Unreal draws every target itself')
    q = measure_run(ref.tasks()[0], workers, quiet); w = predict(ref, ref.theory, q); ok = usable(ref, q)[0]; (su, sv), _ = outline_offset(ref, q, w, workers, quiet); q['u'], q['v'] = q['u'] - su, q['v'] - sv  # centre of mass, as the point sources have it
    have = {(ref.ids[q['observer'][i]], ref.names[q['target'][i] - 1], round(q['frame'][i]/ref.theory.fps, 6)): i for i in np.flatnonzero(ok)}; pairs = [(i, j) for i in np.flatnonzero(good) if (j := have.get((run.ids[r['observer'][i]], run.names[r['target'][i] - 1], round(r['frame'][i]/th.fps, 6)))) is not None]
    if not pairs:
        return dict(run=str(ref.folder), status='no_common_images', count=0)
    i, j = np.array(pairs).T; mi, mj = r['observer'][i], q['observer'][j]; scale = th.f[mi]/ref.theory.f[mj]; u, v = ((q[c][j] - ref.theory.size[mj, a]/2)*scale + th.size[mi, a]/2 for a, c in enumerate('uv')); d = np.hypot(r['u'][i] - u, r['v'][i] - v)
    out = dict(run=str(ref.folder), pixels_per_pixel=round(float(1/np.median(scale)), 3), count=len(d), median_shift_px=[round(float(np.median(r[c][i] - x)), 4) for c, x in (('u', u), ('v', v))]); angle = th.angle_arcsec(mi, r['u'][i], r['v'][i], u, v)
    out['by_kind'] = {f'{a}/{b}': percentiles(d[x], angle[x]) for a in KINDS for b in ('unreal', 'mixed', 'python') if (x := (kind[i] == a) & (drawn[i] == b)).any()}
    point = d[kind[i] == 'point']; bad = len(point) and np.percentile(point, 99) > P99_PX or max(map(abs, out['median_shift_px'])) > SHIFT_PX; return dict(out, status='failed' if bad else 'passed')


def write_reference(run, output, observer, target, width):
    """Scenario of a v1 render with more pixels in which the target is a cube large enough to have a shape; orbit and attitude stay the same."""
    s = json.loads(json.dumps(run.scenario)); t = run.table; output = Path(output).resolve(); output.mkdir(parents=True); seen = t['pixels'] > 0
    if observer is None or target is None:
        r = measure_run(run.tasks()[0], 1, True); good = usable(run, r)[0]; pair = r['observer'][good]*100000 + r['target'][good]
        if not len(pair):
            raise CannotCheck('no target of this run can be measured in its images')
        best = int(np.bincount(pair).argmax()); m, n = best//100000, best % 100000 - 1
    else:
        m, n = run.ids.index(observer), run.names.index(target)
    f = np.unique(t['frame'][seen & (t['observer'] == m) & (t['target'] == n + 1)]); th = run.theory; camera = s['observers'][m]['camera']; k = width/camera['width']; camera.update(width=width, height=round(camera['height']*k)); camera.pop('profile', None)
    distance = th.view(f/th.fps, np.full(len(f), m), np.full(len(f), n))[3]; size = 8*distance.max()/(th.f[m]*k); target = dict(s['objects'][n], model_id='contract-cube', size_m=float(size)); duration = math.ceil((f[-1] + 10)/th.fps)
    near = lambda p: os.path.relpath(p, output).replace('\\', '/')  # noqa: E731
    env = s['environment']; env.update({a: near(ROOT/'environment-packages'/Path(b).parent.name/Path(b).name) for a, b in env.items() if a.endswith('_manifest')})
    s.update(scenario_id=f"{s.get('scenario_id', 'run')}-geometry-reference", objects=[target], observers=[s['observers'][m]], duration_s=max(duration, 1), model_packages=[dict(q, manifest=near(ROOT/'model-packages'/Path(q['manifest']).parent.name/'model.json')) for q in s['model_packages']] + [dict(model_id='contract-cube', manifest=near(ROOT/'model-packages/contract-cube/model.json'))])
    (output/'scenario.json').write_text(json.dumps(s, indent=1), encoding='utf-8'); print(f"參考情境：{output/'scenario.json'}（{run.ids[m]}、目標 {run.names[n]}、{len(f)} 個影格、{width}×{camera['height']}、立方體 {size:.1f} m）")
    print(f'渲染（v1 影像，Unreal 自己畫目標）：\n  py -B Simulation/tools/run_autonomous_world.py --scenario {output/"scenario.json"} --output {output.parent/(output.name + "-run")} --duration {duration} --config Simulation/contracts/run-config-default.json --capture-capacity 8 --spool-capacity 64')
    print(f'比對：\n  py -B Simulation/tools/verify_image_geometry.py --run {run.folder} --reference {output.parent/(output.name + "-run")}')


# ---------------------------------------------------------------- report

FAIL_TEXT = dict(point_p99='點狀目標第 99 百分位超過 1 像素', outside_target='影像質心落在目標範圍外', shift='所有目標一起偏移（像素中心或姿態錯）', time='影像和理論差了固定的時間', roll='畫面繞光軸轉動', scale='畫面大小（視場）不對',
                 swapped='u、v 兩軸對調', missing_images='清單列出的影像檔遺失或讀不到', not_in_images='量測表記錄有像素的目標，在存下來的影像裡找不到', table_mismatch='量測表質心和影像質心差超過門檻', records='量測表和理論對不上：該看到卻沒有記錄，或不該看到卻有', reference='和 Unreal 參考影像不一致', stars_missing='星表上的星在影像裡找不到', stars_extra='影像有星表沒有的星點', stars_p99='星星位置第 99 百分位超過 1 像素', stars_shift='所有星星一起偏移', stars_roll='星空繞光軸轉動',
                 stars_scale='星空放大或縮小', stars_epoch='星表的年代不對', stars_pairs='兩星夾角和星表不符', stars_brightness='星星亮度和星等不成比例')
FAULT_TEXT = dict(attitude_0_1_deg='姿態轉 0.1°', one_frame='時間差一個影格', half_pixel='像素中心差半格', swapped_axes='u、v 對調')
SKIP_TEXT = dict(touches_image_edge='碰到畫面邊緣（質心被切掉）', partly_hidden='部分被擋住', two_targets_overlap='兩個目標重疊', beside_star='緊鄰背景星', saturated='過曝', too_faint='太暗（訊雜比低於 5）')
DRAWN = dict(unreal='Unreal', mixed='混合', python='Python')


RESULTS = dict(seen='有記錄到', too_small='沒有：太小，外形從未蓋到任何像素中心', behind_earth='沒有：整段在地球後面', dark='沒有：整段在地球後面或陰影裡', filtered='沒有：該看到的影格都在被刪除的錄影裡', hidden='沒有：被更近的物體擋住，或量測表記為沒有像素',
               borderline='沒有：只有差不到 0.01 像素的影格，無法判斷', no_model='**沒有：缺少 3D 模型，無法判斷**', unexplained='**沒有，而且沒有原因**')


def passage_section(r, level):
    w = r['passages']; sensor = r['image_format'] == 'sensor'; lost = w['frames_lost']; out = [f'{level}# 每一次通過都有記錄嗎', '', f"用軌道與姿態算出所有觀測者 × 所有目標的 {w['passages']} 次通過（{'光斑' if sensor else '目標'}碰到畫面就算一次），逐影格判斷該不該有像素，再和量測表比：", '', '| 結果 | 通過次數 |', '|---|---|']
    out += [f"| {RESULTS[a].replace('太小，外形從未蓋到任何像素中心', '沒有光碰到畫面') if sensor else RESULTS[a]} | {w['results'][a]} |" for a in RESULTS if w['results'].get(a)]
    inf_note = f"（其中 {w['frames_filtered_inferred']} 個所屬的刪除紀錄只記了開始影格，結束由本工具自己的投影推估）" if w.get('frames_filtered_inferred') else ''
    out += ['', f"逐影格：一定要有像素的有 {w['frames_must']} 個影格，其中 {w['frames_must_seen']} 個有記錄；沒有記錄的 {w['frames_must'] - w['frames_must_seen']} 個裡，錄影被可定軌篩選刪除 {lost['filtered']} 個{inf_note}、被擋住 {lost['hidden']} 個、沒有原因 {lost['unexplained']} 個。另有 {w['frames_borderline']} 個影格差得太少（{'光斑剛碰到邊緣' if sensor else '0.01 像素以內'}，或在地球邊緣 5 公里內），有沒有像素都不算錯。有像素但理論說不該有的影格：{w['frames_seen_but_excluded']} 個。"]
    if w['unexplained']:
        out += ['', '沒有原因的通過（最多列 10 個）：'] + [f"- {x['observer']}／{x['target']}：第 {x['first_frame']}–{x['last_frame']} 影格，{x['frames_without_cause']} 個影格沒有原因，第一個是 {x['first_without_cause']}" for x in w['unexplained'][:10]]
    if w['excluded_examples']:
        out += ['', '不該有卻有像素：' + '、'.join(f"{x['observer']}／{x['target']} 第 {x['frame']} 影格" for x in w['excluded_examples'][:10])]
    return out + ['']


def cell(d, name, digits=3):
    return '–' if d.get(name) is None else f'{d[name]:.{digits}f}'


def section(r, level='##'):
    """The part that also goes into the acceptance report."""
    e, y, k = r['edges'], r['systematic'], r['streak']; v = r['verdict']; c = r['cameras'][0]; w = r['passages']; q = v['parts']; words = dict(passed='通過', failed='**沒通過**', explained='超過門檻，無不明原因', not_measured='**沒有測到**', no_motion_blur='不適用（v1 影像沒有曝光中的移動）', listed='只列出，沒有約定門檻')
    pos_counts = r['position']; pt_n = pos_counts.get('point', {}).get('count', 0); ol_n = pos_counts.get('outline', {}).get('count', 0); st_n = pos_counts.get('streak', {}).get('count', 0)
    t_parts = ([f'點狀 {pt_n} 個適用 {r["limits"]["point_p99_px"]:g} px 門檻'] if pt_n else []) + ([f'有輪廓 {ol_n} 個檢查質心在目標範圍內'] if ol_n else []) + ([f'有條紋 {st_n} 個檢查質心在目標範圍內'] if st_n else [])
    unc = e['undecidable_frames'] + r['appearances']['undecidable_frames']; unc_n = e['with_undecidable'] + r['appearances']['with_undecidable']; over_n = e['explained'] + r['appearances']['explained']
    time_note = f'{over_n} 次進出差超過 1 個影格' + (f'（其中 {unc_n} 次含共 {unc} 個無法判斷的影格）' if unc else '') if q['times']['verdict'] == 'explained' else ''
    star_note = f"多出 {r['stars']['extra']} 個（低於門檻）" if r['stars'].get('extra') and 'stars_extra' not in v['failed'] else ''
    units = dict(targets='個影格', times='次應該看得到的通過', stars='個配對到的星點', streaks='個影格'); names = dict(targets='目標位置', times='出現的時間與紀錄', stars='星空', streaks='條紋長度')
    note = dict(times=time_note, targets=('沒有點狀目標，「第 99 百分位 ≤ 1 像素」這個門檻沒有用到' + ('；' + '、'.join(t_parts) if t_parts else '')) if q['targets']['count'] and v['point_p99'] == 'no_points' else '、'.join(t_parts), stars=star_note)
    same = r['table_against_images']; lim_px = same.get('limit_px', TABLE_IMAGE_PX)
    moved_text = f"；另有 {same['rows_in_unclear_recordings']} 列的錄影被「過度不清楚」篩選移走，不算" if same['rows_in_unclear_recordings'] else ''
    same_text = f"量測表與影像比對：{same.get('rows_compared', 0)} / {same['rows_in_table']} 列（影像找到 {same['rows_in_images']} 列，表上有、影像裡找不到的 {same['rows_not_in_images']} 列{moved_text}），質心最大差 {'–' if same['largest_difference_px'] is None else str(same['largest_difference_px']) + ' px'}（門檻 ≤ {lim_px:g} px）"
    miss_text = f"，清單列出但讀不到的 {r['frames_missing']} 張" if r['frames_missing'] else ''
    gone_text = [f"- 影像裡找不到的（最多列 10 列）：" + '、'.join(f"{x['observer']}／{x['target']} 第 {x['frame']} 影格" for x in same['not_in_images_examples'])] if same['rows_not_in_images'] else []
    out = [f'{level}# 結果', '', '| 項目 | 結果 | 檢查了多少 |', '|---|---|---|'] + [f"| {names[a]} | {words[b['verdict']]} | {b['count']} {units[a]}{'；' + note[a] if note.get(a) else ''} |" for a, b in q.items()] + ['']
    out += ([f"沒通過的原因：{'；'.join(FAIL_TEXT[x] for x in v['failed'])}。", ''] if v['failed'] else []) + ([f"沒有測到的項目（{'、'.join(names[x] for x in v['not_measured'])}）沒有結論，這次執行不能當作它們的證據。", ''] if v['not_measured'] else [])
    out += [f"- 相機：{c['width']}×{c['height']}、視場 {c['horizontal_fov_deg']:g}°、{c['fps']:g} FPS、每像素 {c['arcsec_per_pixel']} 角秒" + (f"；共 {len(r['cameras'])} 種相機" if len(r['cameras']) > 1 else ''), f"- 讀了 {r['frames_read']} 張影像{miss_text}，模擬時間 {r['simulated_s']:g} 秒", f"- {same_text}", *gone_text, '',
           f'{level}# 像素誤差（理論投影與影像質心的距離）', '', '| 目標 | 由誰畫 | 影格數 | 中位數 (px) | 第 95 百分位 (px) | 第 99 百分位 (px) | 中位數／95／99 (角秒) | 門檻 |', '|---|---|---|---|---|---|---|---|']
    for name, d in r['position_by_drawing'].items():
        a, b = name.split('/'); rule = ('第 99 百分位 ≤ 1 px：' + dict(met='達到', missed='沒達到').get(v['point_p99'], '沒達到，扣掉外形後達到')) if a == 'point' else '質心在目標範圍內（≤ 寬/2 + 條紋/2 + 1.5 px，容許 ≤ 1% 超出）'
        out.append(f"| {KINDS[a]} | {DRAWN[b]} | {d['count']} | {cell(d, 'median_px')} | {cell(d, 'p95_px')} | {cell(d, 'p99_px')} | {cell(d, 'median_arcsec', 1)}／{cell(d, 'p95_arcsec', 1)}／{cell(d, 'p99_arcsec', 1)} | {rule} |")
    if not r['position_by_drawing']:
        out.append('| – | – | 0 | – | – | – | – | – |')
    for a, d in r['position_from_outline_middle'].items():
        out.append(f"| {KINDS[a]}，扣掉外形 | Unreal | {d['count']} | {cell(d, 'median_px')} | {cell(d, 'p95_px')} | {cell(d, 'p99_px')} | {cell(d, 'median_arcsec', 1)}／{cell(d, 'p95_arcsec', 1)}／{cell(d, 'p99_arcsec', 1)} | 參考值（無通過門檻） |")
    w = r['outline_error_of_width'] or {}
    if r['position_from_outline_middle']:
        out += ['', '「扣掉外形」：軌道描述的是質量中心，遮罩量到的是模型外形的中心（例如單側的太陽能板會讓兩者差目標寬度的一到兩成）。這幾列用 3D 模型與姿態另外算出外形中心，再和影像比。', '', f"{r['same_middle_as_model']['count']} 個影格中有 {r['same_middle_as_model']['identical']} 個和 Unreal 遮罩的質心完全相同。"]
    if w:
        out += ['', f"有輪廓的目標，誤差是目標寬度的 {100*w['median']:.1f}%（中位數）、{100*w['p99']:.1f}%（第 99 百分位）" + (f"；扣掉外形後是 {100*w['from_outline_middle_median']:.2f}%、{100*w['from_outline_middle_p99']:.2f}%" if 'from_outline_middle_p99' in w else '') + '。']
    skipped = '、'.join(f'{SKIP_TEXT[a]} {b}' for a, b in r['not_measured'].items() if b); out += ['', f"沒有列入的影格：{skipped or '無'}。", '', *passage_section(r, level), f'{level}# 進出視場的時間（有記錄到的通過）', '', '目標中心通過畫面邊緣的時刻，和第一個、最後一個有像素的影格比：', '', '| 比對 | 次數 | 差 1 個影格以內 | 超過（都有明確原因） | 超過（含無法判斷） | 有影格沒有原因 | 無法判斷的影格 | 中位數 (影格) | 最大 (影格) | 中位數／最大 (秒) |', '|---|---|---|---|---|---|---|---|---|---|']
    for name, d in (('進出畫面邊緣', e), ('從地球後面或陰影出現、消失', r['appearances'])):
        out.append(f"| {name} | {d['count']} | {d['within_1_frame']} | {d['explained_certain']} | {d['with_undecidable']} | {d['unexplained']} | {d['undecidable_frames']} | {cell(d, 'median_abs_frames', 1)} | {'–' if d['max_abs_frames'] is None else d['max_abs_frames']} | {cell(d, 'median_abs_s')}／{cell(d, 'max_abs_s')} |")
    causes = {a: e['causes'].get(a, 0) + r['appearances']['causes'].get(a, 0) for a in CAUSES}; out += ['', '超過 1 個影格的主要原因：' + ('；'.join(f'{CAUSES[a]}（{n} 次）' for a, n in causes.items() if n) or '無') + '。', '']
    far = r['largest_differences']
    if far:
        parts = dict(no_pixel='沒有蓋到像素中心', borderline='差不到 0.01 像素，無法判斷', wide='邊緣已在畫面內', filtered='錄影被刪除', hidden='被擋住', unexplained='**沒有原因**')
        out += ['差最多的幾次，中間每個影格的原因：', '', '| 觀測者／目標 | 進或出 | 理論影格 | 實際影格 | 差 | 中間的影格 |', '|---|---|---|---|---|---|'] + [f"| {x['observer']}／{x['target']} | {'進' if x['side'] == 'entry' else '出'} | {x['theory_frame']} | {x['seen_frame']} | {x['frames']:+d} | {'、'.join(f'{parts[a]} {n}' for a, n in x['between'].items() if n)} |" for x in far] + ['']
    out += [f'{level}# 條紋（曝光中的移動）', '']
    if k['count']:
        out += ['| 影格數 | 理論長度中位數／最大 (px) | 長度誤差中位數 (px) | 長度誤差第 95 百分位 (px) | 方向誤差中位數／第 95 百分位 (°) |', '|---|---|---|---|---|', f"| {k['count']} | {k['median_theory_px']}／{k['max_theory_px']} | {k['median_error_px']} | {k['p95_abs_error_px']} | {k['median_angle_deg']}／{k['p95_angle_deg']} |"]
    else:
        out.append(k['note'] + '。')
    if k.get('wide_not_measured'):
        out += ['', f"另有 {k['wide_not_measured']} 個影格是又寬又有條紋的目標；寬度和條紋分不開，沒有量長度。"]
    out += ['', *star_section(r, level), *hand_section(r, level), f'{level}# 共同誤差（所有目標一起偏）', '']
    if y['shift_px']:
        s = y['uncertainty']; out += ['| 項目 | 量到 | 不確定度 | 門檻 |', '|---|---|---|---|'] + [f"| {n} | {a:+.3f} | {'量不出' if s[b] is None else f'{s[b]:.3f}'} | {limit} |" for n, a, b, limit in (('水平偏移 (px)', y['shift_px'][0], 'shift_u_px', SHIFT_PX), ('垂直偏移 (px)', y['shift_px'][1], 'shift_v_px', SHIFT_PX), ('時間差 (影格)', y['time_frames'], 'time_frames', TIME_FRAMES), ('繞光軸轉動 (畫面邊緣 px)', y['roll_px_at_edge'], 'roll_px', EDGE_PX), ('畫面放大 (畫面邊緣 px)', y['scale_px_at_edge'], 'scale_px', EDGE_PX))]
    else:
        out.append('可量的影格太少，沒有計算。')
    if r['sensitivity']:
        out += ['', '同一份影像故意用錯的理論值比對，看這個檢查抓不抓得到：', '', '| 故意加的錯 | 造成的偏移中位數 (px) | 抓到 |', '|---|---|---|'] + [f"| {FAULT_TEXT[x['name']]} | {cell(x, 'size_px', 2)} | {'是' if x['caught'] else '**否**（這次的資料不夠）'} |" for x in r['sensitivity']]
    if 'reference' in r:
        f = r['reference']; out += ['', f'{level}# 和 Unreal 參考影像比對', '', f"參考影像每個像素分成 {f.get('pixels_per_pixel', '–')} 份；共同影格 {f['count']} 個；" + dict(passed='一致', failed='**不一致**', no_common_images='沒有共同的影格')[f['status']] + '。'] + [f"- {KINDS[a.split('/')[0]]}（{DRAWN[a.split('/')[1]]}）：中位數 {cell(d, 'median_px')} px，第 99 百分位 {cell(d, 'p99_px')} px" for a, d in f.get('by_kind', {}).items()]
    return out


def by_hand(e, line):
    """The steps from a line of sight (world axes) to the pixel, computed from the printed numbers only."""
    x, y, z = (sum(a*b for a, b in zip(axis, line)) for axis in e['axes']); f = e['size'][0]/2/math.tan(math.radians(e['fov_deg']/2)); u, v = e['size'][0]/2 + f*x/z, e['size'][1]/2 + f*y/z; deg = lambda a: math.degrees(math.atan(a))  # noqa: E731
    text = lambda v, n: '(' + ', '.join(f'{a:.{n}f}' for a in v) + ')'  # noqa: E731
    return (u, v), [f"相機三個軸的方向（由姿態算出）：右 {text(e['axes'][0], 7)}、下 {text(e['axes'][1], 7)}、前 {text(e['axes'][2], 7)}", f"視線和三個軸各做一次內積（對應分量相乘再相加）：右 {x:.7g}、下 {y:.7g}、前 {z:.7g}",
                    f"偏離光軸的角度：tan α = 右 ÷ 前 = {x/z:.7f}（α = {deg(x/z):.4f}°）；tan β = 下 ÷ 前 = {y/z:.7f}（β = {deg(y/z):.4f}°）", f"焦距：f = ({e['size'][0]} ÷ 2) ÷ tan({e['fov_deg']:g}° ÷ 2) = {f:.3f} 像素",
                    f"像素：u = {e['size'][0]/2:g} + {f:.3f} × ({x/z:.7f}) = **{u:.2f}**；v = {e['size'][1]/2:g} + {f:.3f} × ({y/z:.7f}) = **{v:.2f}**"]


def axes_by_hand(e):
    """From the attitude in the scenario to the three camera axes, with the numbers of one example."""
    show = lambda q: '(' + ', '.join(f'{a:.9f}' for a in q) + ')'  # noqa: E731
    q0, mount = (np.array(e[k], float)/np.linalg.norm(e[k]) for k in ('start_xyzw', 'mount_xyzw')); w = np.array(e['rate_rad_s'], float); size = float(np.linalg.norm(w)); half = size*e['time_s']/2; d = np.r_[w/size*math.sin(half), math.cos(half)] if size and e['turns'] else np.array([0, 0, 0, 1.0]); body = product(q0, d); x, y, z, a = q = product(body, mount)
    return ['', '**範例 1 的相機三個軸怎麼來**（其他範例的軸是同樣算法的結果，直接列出）', '', f"- 四元數寫成 (x, y, z, w)。情境檔裡觀測者開始時的姿態 q₀ = {show(q0)}，角速度 ω = ({', '.join(repr(float(a)) for a in w)}) rad/s（衛星自己的軸），相機裝在衛星上的方向 c = {show(mount)}。",
            f"- 經過 {e['time_s']!r} 秒轉了 |ω| t = {size*e['time_s'] if e['turns'] else 0:.9f} rad，轉動 d = (ω/|ω| × sin(|ω|t/2), cos(|ω|t/2)) = {show(d)}。", '- 相乘的規則：(a ⊗ b) 的 w = aw bw − ax bx − ay by − az bz；x = aw bx + ax bw + ay bz − az by；y = aw by − ax bz + ay bw + az bx；z = aw bz + ax by − ay bx + az bw。',
            f'- 相機姿態 q = (q₀ ⊗ d) ⊗ c = {show(q)}。', f'- 右 = (1 − 2(y² + z²), 2(xy + zw), 2(xz − yw)) = ({1 - 2*(y*y + z*z):.7f}, {2*(x*y + z*a):.7f}, {2*(x*z - y*a):.7f})', f'- 下 = (2(xy − zw), 1 − 2(x² + z²), 2(yz + xw)) = ({2*(x*y - z*a):.7f}, {1 - 2*(x*x + z*z):.7f}, {2*(y*z + x*a):.7f})', f'- 前 = (2(xz + yw), 2(yz − xw), 1 − 2(x² + y²)) = ({2*(x*z + y*a):.7f}, {2*(y*z - x*a):.7f}, {1 - 2*(x*x + y*y):.7f})']


def hand_section(r, level):
    out = [f'{level}# 手算範例（用計算機可以重做）', '', '起點是程式給的數字：觀測者與目標的位置讀自軌跡檔（GMAT 算的），相機三個軸由姿態算出。範例 1 連軸的算法也列出來，可以從情境檔的姿態重做到像素；範例 2、3 從軸開始。星星的範例從修正後的赤經、赤緯開始，自行、視差、光行差的修正由程式算，沒有逐步列出。', '']; steps = []; names = dict(center='畫面中央', edge='畫面邊緣', corner='畫面角落')
    if r['examples']:
        out += ['| 位置 | 觀測者／目標／影格 | 手算 (u, v) | 影像量到 (u, v) | 差 (px) |' + ' 算上外形的中心 (u, v) |' * any(e['outline_middle'] for e in r['examples']), '|---|---|---|---|---|' + '---|' * any(e['outline_middle'] for e in r['examples'])]
    for i, e in enumerate(r['examples'], 1):
        line = [round(b - a, 3) for a, b in zip(e['eye_m'], e['target_m'])]; (u, v), text = by_hand(e, line); away = math.hypot(u - e['measured'][0], v - e['measured'][1]); pair = lambda a: f'({a[0]:.2f}, {a[1]:.2f})'  # noqa: E731
        out.append(f"| {names[e['place']]} | {e['observer']}／{e['target']}／{e['frame']} | {pair((u, v))} | {pair(e['measured'])} | {away:.2f} |" + (f" {pair(e['outline_middle']) if e['outline_middle'] else '–'} |" if any(x['outline_middle'] for x in r['examples']) else ''))
        steps += ['', f"**範例 {i}（{names[e['place']]}）**：{e['observer']} 在第 {e['time_s']:g} 秒看目標 {e['target']}", '', f"1. 觀測者位置 (m)：({', '.join(f'{a:.3f}' for a in e['eye_m'])})；目標位置 (m)：({', '.join(f'{a:.3f}' for a in e['target_m'])})", f"2. 視線＝目標減觀測者：({', '.join(f'{a:.3f}' for a in line)})，距離 {math.sqrt(sum(a*a for a in line)):.1f} m"] + [f'{k}. {x}' for k, x in enumerate(text, 3)] + (axes_by_hand(e) if i == 1 else [])
    e = r['stars'].get('example')
    if e:
        a, d = (math.radians(x) for x in e['ra_dec_deg']); line = [round(x, 7) for x in (math.cos(d)*math.cos(a), math.cos(d)*math.sin(a), math.sin(d))]; (u, v), text = by_hand(e, line)
        steps += ['', f"**範例 {len(r['examples']) + 1}（星星）**：{e['observer']} 第 {e['frame']} 影格的 HIP {e['hip']}（{e['vmag']} 等）", '', f"1. 星表（1991.25 年）：赤經 {e['catalogue_ra_dec_deg'][0]:.6f}°、赤緯 {e['catalogue_ra_dec_deg'][1]:.6f}°；程式加上自行、視差、光行差後：赤經 α = {e['ra_dec_deg'][0]:.6f}°、赤緯 δ = {e['ra_dec_deg'][1]:.6f}°",
                  f"2. 方向＝(cos δ cos α, cos δ sin α, sin δ) = ({', '.join(f'{x:.7f}' for x in line)})"] + [f'{k}. {x}' for k, x in enumerate(text, 3)] + [f"8. 影像量到 ({e['measured'][0]:.2f}, {e['measured'][1]:.2f})，差 {math.hypot(u - e['measured'][0], v - e['measured'][1]):.2f} 像素"]
    return out + steps + [''] if steps else []


STAR_FAULTS = dict(mirrored='天空左右相反', ra_sign='赤經正負號相反', rotated_0_1_deg='姿態轉 0.1°', no_proper_motion='星表停在 1991.25 年（沒加自行）', equinox_of_date='星表用了當日的赤道與春分點（多算歲差）')


def star_section(r, level):
    s = r['stars']; out = [f'{level}# 星空（星表位置與影像上的星點）', '']
    if s['status'] != 'checked':
        return out + [dict(no_catalogue='找不到星表，沒有檢查。', no_stars='抽到的影像裡沒有應該看得到的星星，沒有結論。')[s['status']], '']
    out += [f"抽 {s['pictures']} 張影像，星表是 Hipparcos（到 {s['faintest_magnitude']} 等）。星表位置加上 {s['years_of_motion']} 年的自行、視差與光行差，不加歲差（座標軸是 ICRS）。先在影像上找出所有星點，再和星表配對。", '', '| 應該看得到 | 配對到 | 缺少 | 多出來 |', '|---|---|---|---|', f"| {s['expected']} | {s['matched']} | {s['missing']} | {'沒有判斷（星表不夠深）' if s['extra'] is None else s['extra']} |", '']
    z = s['left_out']; out += [f"星表有 {s['in_picture']} 個星點的位置落在這些畫面內，上表只用其中 {s['expected']} 個。沒有用的 {s['in_picture'] - s['expected']} 個：離畫面邊緣太近、光點會被切掉 {z['border']}；離目標 8 像素內 {z['near_target']}；被地球（含 120 公里大氣）、月球、太陽或其他衛星擋住或太靠近 {z['covered']}；8 像素內有另一顆亮度 5% 以上的星，兩個光點會混在一起 {z['blended']}" + (f"；太暗（預期訊雜比低於 10）{z['faint']}" if r['image_format'] == 'sensor' else '') + '。這些星的位置沒有檢查。', '']
    if s.get('limits'):
        sl = s['limits']; lim_parts = [f"缺少 ≤ {sl['missing_max']} 個（max(1, 1% × 應該看得到)）"]
        if sl['extra_max'] is not None:
            lim_parts.append(f"多出來 ≤ {sl['extra_max']} 個（max(1, 1% × 偵測到的星點)）")
        lim_parts += [f"位置誤差第 99 百分位 ≤ {sl['p99_px']:g} px", f"共同偏移 ≤ {sl['shift_px']:g} px、轉動與放大 ≤ {sl['edge_px']:g} px（且超過 3 倍不確定度）", f"兩星夾角第 99 百分位 ≤ {sl['pair_p99_arcsec']} 角秒", f"自行年份比例誤差 ≤ {sl['motion_share']:g}（且超過 4 倍不確定度）"]
        if sl.get('brightness_slope') is not None:
            lim_parts.append(f"亮度斜率 |斜率 + 0.4| ≤ max({sl['brightness_slope']:g}, 4 × 不確定度)")
        out += ['星空門檻：' + '；'.join(lim_parts) + '。', '']
    if s['extra']:
        ex_note = f"（{s['extra']} / {s['spots']} = {100*s['extra']/max(1, s['spots']):.2f}%，低於門檻 {s['limits']['extra_max']} 個所以仍算通過，但未修正前不代表星空圖完全沒有假星。）" if s.get('limits') and s['limits']['extra_max'] is not None and s['extra'] <= s['limits']['extra_max'] else ''
        out += ['多出來的星點：' + '；'.join(f"{x['observer']} 第 {x['frame']} 影格 ({x['u']}, {x['v']})，天空方向 赤經 {x['ra_deg']}°、赤緯 {x['dec_deg']}°" for x in s['extra_examples'][:5]) + '。方向相同就是固定在星空圖上的假星。' + ex_note, '']
    if 'position' in s:
        d, a, b = s['position'], s['pairs'], s['brightness']; out += ['| 項目 | 數量 | 中位數 | 第 95 百分位 | 第 99 百分位 |', '|---|---|---|---|---|', f"| 位置誤差 (px) | {d['count']}（{d['different_stars']} 顆不同的星） | {d['median_px']:.3f} | {d['p95_px']:.3f} | {d['p99_px']:.3f} |", f"| 位置誤差 (角秒) | {d['count']} | {d['median_arcsec']} | {d['p95_arcsec']} | {d['p99_arcsec']} |"]
        if a['count']:
            out += [f"| 兩星夾角誤差 (角秒) | {a['count']} 對 | {a['median_arcsec']} | {a['p95_arcsec']} | {a['p99_arcsec']} |", '', f"兩星夾角（{a['smallest_deg']}° 到 {a['largest_deg']}°）只用像素和視場算，和姿態無關，也是真的 star tracker 認星的方法；星表那一邊用 haversine 公式。左右相反的天空夾角不變，要靠位置比對才抓得到。"]
        if 'slope' in b:
            out += ['', f"亮度：{b['count']} 個星點（{b['magnitudes'][0]} 到 {b['magnitudes'][1]} 等），log₁₀(光量) 對星等的斜率 {b['slope']} ± {b['slope_uncertainty']}，理論 −0.4（差 1 等，光量差 10^0.4 ≈ 2.512 倍）" + (f"；光量是理論值的 {b['light_of_expected']} 倍。" if 'light_of_expected' in b else '。v1 影像是給人看的 8 位元畫面，亮度經過色調轉換，而且光點大小固定，斜率不會是 −0.4，所以只列出、不判定。')]
        f = s['fit']; out += ['', f"所有星星一起偏 ({f['shift_u_px'][0]:+.3f}, {f['shift_v_px'][0]:+.3f}) px；繞光軸轉 {f['roll_px'][0]:+.3f} px、畫面放大 {f['scale_px'][0]:+.3f} px（都是畫面邊緣的值）；由自行推算的星表年份差 {s['epoch_error_years'][0]:+.1f} ± {s['epoch_error_years'][1]:.1f} 年。"]
    out += ['', f"限制：模擬用第一顆觀測者在開始時刻看到的方向給所有觀測者，其他觀測者的光行差因此最多差 {s['shared_direction_error_arcsec']} 角秒。"]
    if s.get('against_program_directions_arcsec'):
        out[-1] += f"這裡用三角函數算的方向，和程式（Astropy）的方向最多差 {s['against_program_directions_arcsec']['max']} 角秒。"
    if s.get('sensitivity'):
        out += ['', '| 故意加的錯 | 星星移動中位數／最大 (px) | 配對到的比例 | 抓到 |', '|---|---|---|---|'] + [f"| {STAR_FAULTS[x['name']]} | {'整片不同' if x['median_px'] is None else str(x['median_px']) + '／' + str(x['max_px'])} | {100*x['matched_share']:.0f}% | {'是' if x['caught'] else '**否**（太小或星星不夠多）'} |" for x in s['sensitivity']]
    return out + ['']


def markdown(r):
    python = any(k.endswith(('python', 'mixed')) for k in r['position_by_drawing']); sensor = r['image_format'] == 'sensor'; out = [f"# 影像幾何驗證：`{r['scenario_id'] or Path(r['run']).name}`", '', *section(r), '', '## 這個檢查有多獨立', '', '- 投影、姿態與星表方向的算式由本工具另外寫，沒有呼叫渲染、成像或理想層的程式。', '- 下面這些資料和模擬共用。資料本身錯了，兩邊會一起錯，這裡看不出來：', '', '| 共用的資料 | 用在哪裡 | 它錯了，會看不出什麼 |', '|---|---|---|',
        '| `scenario.json` 的相機、姿態、角速度、時刻 | 理論投影 | 情境本身寫錯的相機或姿態 |', '| `native/trajectory.bin` | 觀測者、目標、太陽、月球的位置 | 軌道算錯 |', '| `native/world.json` 的縮放、半徑、模擬長度 | 外形、目標寬度、分類、該有多少影格 | 目標畫得太大或太小（外形會跟著錯）、提早結束 |', '| `native/packages/` 的 3D 模型與姿態設定 | 外形中心、該不該有像素 | 用錯模型 |',
        '| 量測表 `capture/measurements/` | 哪些影格有像素、是否被擋住' + ('、目標亮度' if sensor else '') + ' | 影像有目標但程式沒寫進表時，會當成漏記；「量測表記為沒有像素」這個原因也只是照表，沒有回頭看影像 |', '| 遮罩 `instance/` 的編號 | 哪個光點是哪個目標' + ('' if sensor else '、目標的像素') + ' | 兩個很近的目標編號互換' + ('；遮罩是 Python 畫的' if sensor else '') + ' |', '| `capture/manifest.json` | 有哪些錄影、哪些錄影被刪除 | 不該刪的錄影被刪：這裡只確認那些影格在刪除範圍內（舊執行只記開始影格時，結束由本工具自己的投影推估），不重做篩選 |']
    if sensor:
        out += ['| `native/sensor.json` | 曝光時間、光斑大小、底值、零等光量、最暗星等 | 曝光時間或亮度基準設錯：條紋長度與星星亮度會一起錯 |', '| `native/sensor-stars.npz` | 只用來略過緊鄰背景星的目標 | 該略過的沒有略過，或反過來 |']
    out += ['| Hipparcos 星表 | 星星的位置與星等 | 星表本身的錯 |', '', '- Unreal 畫的目標：影像由另一套程式產生，算是獨立的驗證。']
    if python:
        out.append('- Python 放上去的光點：位置由 `adapter/sensor_scene.py` 用同一條公式算出。這裡是另寫一次公式再從影像量回來，抓得到程式寫錯，抓不到公式本身的觀念錯誤，也沒有驗證 Unreal。' + ('' if 'reference' in r else '要完全獨立，需要用 `--reference` 和 Unreal 的高解析度影像比對；這次沒有做。'))
    if sensor:
        out += ['- 感測器影像的星星也是 Python 依同一份星表放的：抓得到位置、方向與年代的錯，但不是 Unreal 的獨立驗證。', '- 感測器影像的第一個與最後一個可見影格由 Python 的遮罩決定，不是從影像偵測；光很弱時影像上其實看不到。']
    else:
        out.append('- v1 影像的星空圖由 Python 畫一次，再由 Unreal 依相機姿態投影到畫面；星空圖每格約 50–100 角秒，推測是星星位置誤差的主要來源。')
    if r['worst']:
        out += ['', '## 誤差最大的影格（不含有輪廓的目標）', '', '| 觀測者 | 目標 | 影格 | 種類 | 誤差 (px) | 扣掉外形 (px) | 目標寬度 (px) | 訊雜比 |', '|---|---|---|---|---|---|---|---|'] + [f"| {w['observer']} | {w['target']} | {w['frame']} | {KINDS[w['kind']]} | {w['error_px']} | {'–' if w['error_from_outline_middle_px'] is None else w['error_from_outline_middle_px']} | {w['width_px']} | {'–' if w['snr'] is None else w['snr']} |" for w in r['worst']]
    return '\n'.join(out) + '\n'


def main():
    a = argparse.ArgumentParser(description='Image geometry check of a finished run (V2-16)'); a.add_argument('--run', type=Path, required=True); a.add_argument('--output', type=Path, help='folder of the two report files (default: the run)')
    a.add_argument('--workers', type=int, default=max(1, min(8, (os.cpu_count() or 2)//2))); a.add_argument('--reference', type=Path, help='v1 run of the same observers and targets, drawn by Unreal with more pixels'); a.add_argument('--write-reference', type=Path, help='only write the scenario of such a run')
    a.add_argument('--catalogue', type=Path, help='Hipparcos FITS table (default: the project cache; without it the V <= 6 catalogue in the run)'); a.add_argument('--star-frames', type=int, default=40, help='pictures for the star check'); a.add_argument('--observer'); a.add_argument('--target', type=int); a.add_argument('--reference-width', type=int, default=2048); a = a.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding='utf-8', errors='replace')
    try:
        if a.write_reference:
            write_reference(Run(a.run), a.write_reference, a.observer, a.target, a.reference_width); return 0
        set_aside(a.output or a.run); r = check_run(a.run, a.workers, output=a.output, reference=a.reference, catalogue=a.catalogue, star_frames=a.star_frames)
    except CannotCheck as error:
        print(f'cannot check: {error}', file=sys.stderr); return 2
    print('\n'.join(section(r))); print(f"\n報告：{Path(a.output or a.run).resolve()/'geometry-report.md'}"); print(f"image geometry: {r['verdict']['status']} {' '.join(r['verdict']['failed'])}"); return int(r['verdict']['status'] == 'failed')


if __name__ == '__main__':
    raise SystemExit(main())
