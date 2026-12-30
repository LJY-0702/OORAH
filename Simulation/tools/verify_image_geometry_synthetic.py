"""Checks of tools/verify_image_geometry.py on small made-up runs (V2-16; pure tier: numpy and Pillow, no Unreal, no GMAT).

The images are drawn here by casting a ray through every pixel centre (v1 masks) or by adding up exposed light spots
(sensor images), with rotation matrices, so nothing is shared with the tool. Three cameras differ in field of view, image
shape, size, frame rate and image format. A correct run must pass. The same run drawn with one mistake must fail, and the
report must name the kind of mistake: camera turned by 0.1 degree, one frame late, pixel centres half a pixel off, u and v swapped.
Two more runs show 5000 made-up stars, once as Unreal's 8-bit picture and once as a sensor image; there the mistakes are a mirrored sky,
right ascension with the wrong sign, a camera turned by 0.1 degree and a star table without its proper motion.
In the wide camera every target is a turning box whose middle is far from the centre of mass, which the tool must allow for.
"""
import ast
import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import image_geometry_stars as star_tool, summarize_run, verify_image_geometry as tool  # noqa: E402

FAILED = []
ERF = np.vectorize(math.erf)
SIGMA, PEDESTAL = 0.7, 100
FAULTS = dict(attitude=dict(turn_deg=0.1), late=dict(late=1), half_pixel=dict(shift=0.5), swapped=dict(swap=True))
# u0, v0 -> u1, v1 in units of the image size (0..1 is inside), range m, diameter px, first and last second of the crossing
WIDE = dict(name='wide-v1', fov=30, size=(160, 120), fps=30, seconds=4, exposure=None, paths=[
    (-.1, .3, 1.1, .7, 5e4, 3.4, .3, 3.6), (.2, 1.1, .8, -.1, 8e4, 3.8, .2, 3.4), (.9, -.1, .4, 1.1, 6e4, 3.0, .5, 3.7), (-.2, .8, 1.2, .2, 2e4, 14.0, .3, 3.5)])
TELE = dict(name='tele-sensor', fov=8, size=(128, 160), fps=10, seconds=6, exposure=.08, noise=True, paths=[
    (-.1, .2, 1.1, .9, 3e5, .1, .5, 3.4), (1.1, .6, -.1, .3, 2e5, .3, 1.0, 5.2), (.3, -.1, .7, 1.1, 2e5, .1, 1.4, 5.5), (.2, .3, .35, .4, 4e5, .1, 0, 6)])
LARGE = dict(TELE, name='reference', size=(256, 320), exposure=None, paths=[(*p[:5], 9.0, *p[6:]) for p in TELE['paths']])  # the same world in more pixels, targets drawn as solid boxes
FAST = dict(name='very-wide-sensor', fov=70, size=(96, 96), fps=5, seconds=16, exposure=.01, noise=False, paths=[
    (-.1, .15, 1.1, .8, 4e5, .1, 1, 14), (.8, 1.1, .1, -.1, 3e5, .2, 2, 15), (1.1, .4, -.1, .7, 3e5, .1, 1.5, 14.5)])


SKY = dict(name='sky-sensor', fov=30, size=(256, 192), fps=2, seconds=8, exposure=.08, noise=True, sky=True, paths=[(-.1, .2, 1.1, .9, 3e5, .1, .5, 7.5), (1.1, .6, -.1, .3, 2e5, .3, .5, 7.5)])
SKY_V1 = dict(SKY, name='sky-v1', exposure=None, paths=[(*p[:5], 6.0, *p[6:]) for p in SKY['paths']])
SKY_FAULTS = dict(mirrored=(dict(mirror=True), 'stars_missing'), ra_sign=(dict(ra_sign=True), 'stars_missing'), attitude=(dict(turn_deg=.1), 'stars_shift'), no_proper_motion=(dict(old_table=True), 'stars_epoch'))
EPOCH, ZERO_E = '2026-10-12T00:00:00Z', 3e6
# HIP, right ascension, declination, proper motion (mas/yr), parallax (mas); direction by Astropy/ERFA for EPOCH and an observer moving at VELOCITY
VELOCITY = (4198.641954283931, -1791.365259746589, 6057.721051030391)
ASTROPY = [(71683, 219.92041034, -60.83514707, -3678.19, 481.84, 742.12, -0.374255759, -0.312229025, -0.873181346), (104214, 316.71181258, 38.74149446, 4155.1, 3258.9, 287.13, 0.567981528, -0.533973523, 0.626314028),
           (11767, 37.94614689, 89.26413805, 44.22, -11.74, 7.56, 0.010105227, 0.007984398, 0.999917063), (30438, 95.98787763, -52.69571799, 19.99, 23.67, 10.43, -0.063244099, 0.602822107, -0.795365131),
           (8102, 26.02136441, -15.93955597, -1721.82, 854.07, 274.17, 0.86422572, 0.421669705, -0.274424062), (65474, 201.2983523, -11.16124491, -42.5, -31.73, 12.44, -0.914120715, -0.35627532, -0.193523164)]
BOX, BOX_AT, BOX_TURN = np.array([.9, .3, .2]), np.array([.35, .1, -.05]), [.5, -.5, -.5, .5]  # half sides and middle in file axes; file axes -> body axes


def box_file():
    """The box as a glTF binary: 8 corners, 12 triangles."""
    at = np.array([[x, y, z] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)])*BOX + BOX_AT; index = np.array([0, 1, 3, 0, 3, 2, 4, 6, 7, 4, 7, 5, 0, 4, 5, 0, 5, 1, 2, 3, 7, 2, 7, 6, 0, 2, 6, 0, 6, 4, 1, 5, 7, 1, 7, 3], '<u2')
    data = at.astype('<f4').tobytes() + index.tobytes(); head = json.dumps(dict(asset=dict(version='2.0'), meshes=[dict(primitives=[dict(attributes=dict(POSITION=0), indices=1)])], buffers=[dict(byteLength=len(data))],
        accessors=[dict(bufferView=0, componentType=5126, count=8, type='VEC3'), dict(bufferView=1, componentType=5123, count=36, type='SCALAR')], bufferViews=[dict(buffer=0, byteOffset=0, byteLength=96), dict(buffer=0, byteOffset=96, byteLength=72)])).encode()
    head += b' '*(-len(head) % 4); return struct.pack('<4sII', b'glTF', 2, 28 + len(head) + len(data)) + struct.pack('<I4s', len(head), b'JSON') + head + struct.pack('<I4s', len(data), b'BIN\0') + data


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
    if not ok:
        FAILED.append(name)


def matrix(q):
    x, y, z, w = np.asarray(q, float)/np.linalg.norm(q)
    return np.array([[1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)], [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)], [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]])


def turn(vector):
    """Rotation matrix of a rotation vector (rad)."""
    a = np.linalg.norm(vector)
    if a == 0:
        return np.eye(3)
    x, y, z = np.asarray(vector)/a; k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]]); return np.eye(3) + math.sin(a)*k + (1 - math.cos(a))*k @ k


def made_up_stars():
    rng = np.random.default_rng(4); n = 5000; fast = np.where(rng.random(n) < .2, 8000, 200)
    return dict(hip=np.arange(n) + 1, ra=rng.uniform(0, 360, n), dec=np.degrees(np.arcsin(rng.uniform(-1, 1, n))), pm_ra=rng.uniform(-1, 1, n)*fast, pm_dec=rng.uniform(-1, 1, n)*fast, vmag=rng.uniform(2, 6, n), parallax=np.full(n, 1e-6))


def star_directions(t, velocity, fault):
    """Like the simulation, but by turning along great circles: proper motion, then aberration as a turn towards the motion."""
    a, d = np.radians(t['ra']), np.radians(t['dec']); pole = np.array([0, 0, 1.0]); s = np.stack([np.cos(d)*np.cos(a), np.cos(d)*np.sin(a), np.sin(d)], 1); east = np.cross(pole, s); east /= np.linalg.norm(east, axis=1, keepdims=True)
    way = t['pm_ra'][:, None]*east + t['pm_dec'][:, None]*np.cross(s, east); size = np.linalg.norm(way, axis=1, keepdims=True); angle = np.radians(size/3.6e6)*(0 if fault.get('old_table') else 35.53); s = s*np.cos(angle) + way/size*np.sin(angle)
    beta = (star_tool.earth_velocity(26.777) + velocity)/299792458.0; side = beta - (s @ beta)[:, None]*s; angle = np.linalg.norm(side, axis=1, keepdims=True); s = s*np.cos(angle) + side/angle*np.sin(angle); return s*[1, -1, 1] if fault.get('ra_sign') else s


class World:
    """Two satellites with turning, tilted cameras, and targets that cross the first or the second image."""

    def __init__(self, case):
        self.case = case; self.w, self.h = case['size']; self.f = self.w/(2*math.tan(math.radians(case['fov'])/2))
        self.start = np.array([[7.0e6, 0, 0], [0, 7.1e6, 1e5]]); self.v = np.array([[0, 7500.0, 0], [-7400.0, 0, 300.0]]); self.a = np.array([[-8.1, 0, 0], [0, -7.9, 0]])
        out = [matrix([0, math.sin(math.pi/4), 0, math.cos(math.pi/4)]), matrix([-math.sin(math.pi/4), 0, 0, math.cos(math.pi/4)])]  # +Z of the body points away from the Earth
        tilt = turn([.05, -.03, .4]); self.body = [out[0] @ turn([0, 0, .7]), out[1] @ turn([.02, 0, -1.1])]; self.mount = tilt
        self.rate = np.array([[0, .0011, .002], [.001, 0, -.0015]]); self.offset = np.array([.4, -.2, .7]); self.targets = []; self.sky = made_up_stars() if case.get('sky') else None
        for k, (u0, v0, u1, v1, distance, width, t0, t1) in enumerate(case['paths']):
            o = k % 2; ends = []
            for t, u, v in ((t0, u0, v0), (t1, u1, v1)):
                r, c = self.camera(o, t); ray = np.array([(u - .5)*self.w/self.f, (v - .5)*self.h/self.f, 1]); ends.append(c - self.place(self.start[o], self.v[o], self.a[o], t) + r @ ray/np.linalg.norm(ray)*distance)
            speed = (ends[1] - ends[0])/(t1 - t0); self.targets.append((self.start[o] + ends[0] - speed*t0, self.v[o] + speed, self.a[o], width*distance/self.f))

    @staticmethod
    def place(p, v, a, t):
        return p + v*t + a*t*t/2

    def camera(self, o, t):
        body = self.body[o] @ turn(self.rate[o]*t); return body @ self.mount, self.place(self.start[o], self.v[o], self.a[o], t) + body @ self.offset

    def attitude(self, k, t):
        return turn([.3*k, .5, -.2*k]) @ turn(np.array([.2, -.3, .4])*t)

    def scale(self, k):
        return self.targets[k][3]/(2*np.linalg.norm(BOX))

    def seen(self, o, k, t, fault):
        """Target in camera axes at this time, with the mistake."""
        r, c = self.camera(o, t + fault.get('late', 0)/self.case['fps']); r = r @ turn([math.radians(fault.get('turn_deg', 0)), 0, 0])
        p, v, a, _ = self.targets[k]; return r.T @ (self.place(p, v, a, t + fault.get('late', 0)/self.case['fps']) - c)

    def crossed(self, rows):
        """Does every crossing time of the report change inside to outside here too, within a millisecond?"""
        def inside(e, t):
            c = self.seen(int(e['observer'][-1]), e['target'] - 501, t, {}); return bool(c[2] > 0 and abs(c[0]/c[2]*self.f) < self.w/2 and abs(c[1]/c[2]*self.f) < self.h/2)
        return all([inside(e, e['theory_s'] - .001), inside(e, e['theory_s'] + .001)] == [e['side'] == 'exit', e['side'] == 'entry'] for e in rows if e['type'] == 'edge')

    def draw(self, o, frame, fault, rng):
        """(mask, sensor image or None). Pixel (row, column) looks at column + 0.5, row + 0.5."""
        self.alone = {}; t = frame/self.case['fps']; mask = np.zeros((self.h, self.w), np.uint16); half = .5 + fault.get('shift', 0)
        light = np.zeros(mask.shape); far = sorted(range(len(self.targets)), key=lambda k: -np.linalg.norm(self.seen(o, k, t, fault)))
        for k in far:
            if self.case['exposure'] is None:  # does the ray enter all three pairs of planes of the box before it leaves one?
                c = self.seen(o, k, t, fault); late = t + fault.get('late', 0)/self.case['fps']; axes = turn([math.radians(fault.get('turn_deg', 0)), 0, 0]).T @ self.camera(o, late)[0].T @ self.attitude(k, late) @ matrix(BOX_TURN)
                x, y = np.meshgrid((np.arange(self.w) + half - self.w/2)/self.f, (np.arange(self.h) + half - self.h/2)/self.f); ray = np.stack([y, x, np.ones_like(x)] if fault.get('swap') else [x, y, np.ones_like(x)], -1) @ axes; start = -(c @ axes)/self.scale(k) - BOX_AT
                a, b = (-BOX - start)/ray, (BOX - start)/ray; own = (np.minimum(a, b).max(-1) < np.maximum(a, b).min(-1)) & (c[2] > 0); mask[own] = k + 1; self.alone[k + 1] = int(own.sum())
                continue
            own = np.zeros(mask.shape); n = 21
            for s in (np.arange(n) + .5)/n - .5:
                c = self.seen(o, k, t + s*self.case['exposure'], fault); c = c[[1, 0, 2]] if fault.get('swap') else c
                if c[2] > 0:
                    u, v = self.f*c[0]/c[2] + self.w/2 - fault.get('shift', 0), self.f*c[1]/c[2] + self.h/2 - fault.get('shift', 0)
                    if -5*SIGMA < u < self.w + 5*SIGMA and -5*SIGMA < v < self.h + 5*SIGMA:
                        x, y = (np.diff(ERF((np.arange(size + 1) - at)/(SIGMA*math.sqrt(2)))/2) for size, at in ((self.w, u), (self.h, v))); own += np.outer(y, x)*30000/n
            if own.max() > 0:
                mask[own >= .2*own.max()] = k + 1; light += own
        if self.sky is not None:
            r, _ = self.camera(o, t); r = r @ turn([math.radians(fault.get('turn_deg', 0)), 0, 0]); c = star_directions(self.sky, self.v[0], fault) @ r; c = c*[-1 if fault.get('mirror') else 1, 1, 1]; u, v = self.f*c[:, 0]/c[:, 2] + self.w/2, self.f*c[:, 1]/c[:, 2] + self.h/2
            y, x = np.indices(light.shape) + .5; picture = np.zeros(light.shape)
            for i in np.flatnonzero((c[:, 2] > 0) & (u > -5) & (u < self.w + 5) & (v > -5) & (v < self.h + 5)):
                if self.case['exposure'] is None:  # a disc of 2 px radius with soft edge
                    picture = np.maximum(picture, np.clip(2.5 - np.hypot(x - u[i], y - v[i]), 0, 1)*255*10**(-.2*(self.sky['vmag'][i] - 2)))
                else:
                    a, b = (np.diff(ERF((np.arange(size + 1) - at)/(SIGMA*math.sqrt(2)))/2) for size, at in ((self.w, u[i]), (self.h, v[i]))); light += np.outer(b, a)*ZERO_E*10**(-.4*self.sky['vmag'][i])
            if fault.get('ghost'):  # a star that no catalogue has, fixed in the sky
                picture = np.maximum(picture, np.clip(2.5 - np.hypot(x - 60 - t, y - 90), 0, 1)*200)
            self.picture = np.repeat(np.where(mask > 0, 200, picture)[..., None], 3, 2).astype(np.uint8)
        if self.case['exposure'] is None:
            return mask, None
        if self.case['noise']:
            light = rng.poisson(light + 3) + rng.normal(0, 5, light.shape)
        return mask, np.clip(np.rint(light + PEDESTAL), 0, 65535).astype(np.uint16)

    def write(self, run, fault):
        """A finished run: the files that docs 02 section 5 describes, and only the fields the tool reads."""
        case = self.case; fps = case['fps']; total = case['seconds']*fps; native = run/'native'; native.mkdir(parents=True); rng = np.random.default_rng(1)
        times = np.arange(case['seconds'] + 1.0); sun, moon = (np.array([1.2e11, 9e10, 0]), np.zeros(3), np.zeros(3)), (np.array([0, 0, 3.8e8]), np.zeros(3), np.zeros(3))
        movers = [t[:3] for t in self.targets] + list(zip(self.start, self.v, self.a)) + [sun, moon]
        states = np.array([[[*self.place(p, v, a, t), *(v + a*t)] for p, v, a in movers] for t in times], '<f8')
        (native/'trajectory.bin').write_bytes(struct.pack('<8sIIQdd', b'BSTTRJ02', 2, len(movers), len(times), 1.0, times[-1]) + states.tobytes())

        def quaternion(m):
            k = np.array([[m[0, 0]-m[1, 1]-m[2, 2], 0, 0, 0], [m[0, 1]+m[1, 0], m[1, 1]-m[0, 0]-m[2, 2], 0, 0],
                          [m[0, 2]+m[2, 0], m[1, 2]+m[2, 1], m[2, 2]-m[0, 0]-m[1, 1], 0], [m[2, 1]-m[1, 2], m[0, 2]-m[2, 0], m[1, 0]-m[0, 1], np.trace(m)]])
            return np.linalg.eigh(k)[1][:, -1].tolist()
        camera = dict(projection='pinhole', width=self.w, height=self.h, horizontal_fov_deg=case['fov'], exposure_s=case['exposure'] or .0333, pointing=dict(mode='body_fixed'),
                      body_from_camera=dict(translation_m=self.offset.tolist(), quaternion_xyzw=quaternion(self.mount)))
        if self.sky is not None:
            (native/'environment/starfield').mkdir(parents=True); names = dict(hip='hip', ra='ra_deg', dec='dec_deg', pm_ra='pm_ra_cosdec_mas_yr', pm_dec='pm_dec_mas_yr', parallax='parallax_mas', vmag='vmag')
            (native/'environment/starfield/catalogue.json').write_text(json.dumps([{b: float(self.sky[a][i]) for a, b in names.items()} for i in range(len(self.sky['hip']))]))
        if self.sky is not None and case['exposure']:
            np.savez(native/'sensor-stars.npz', direction=star_directions(self.sky, self.v[0], {}), vmag=self.sky['vmag'])
        still = dict(position_m=[0, 0, 0], velocity_m_s=[0, 0, 0], quaternion_body_to_world_xyzw=[0, 0, 0, 1], angular_velocity_body_rad_s=[0, 0, 0])
        s = dict(epoch_utc=EPOCH, fps=fps, duration_s=case['seconds'], objects=[dict(instance_id=501 + k, model_id='box', size_m=t[3], albedo=.2, initial_state=dict(still, quaternion_body_to_world_xyzw=quaternion(self.attitude(k, 0)), angular_velocity_body_rad_s=[.2, -.3, .4])) for k, t in enumerate(self.targets)],
                 observers=[dict(observer_id=f'sat-{o}', camera=camera, initial_state=dict(still, velocity_m_s=self.v[o].tolist(), quaternion_body_to_world_xyzw=quaternion(self.body[o]), angular_velocity_body_rad_s=self.rate[o].tolist())) for o in (0, 1)])
        (run/'scenario.json').write_text(json.dumps(s)); radius = [dict(radius_m=t[3]/2, scale=self.scale(k)) for k, t in enumerate(self.targets)]
        package = native/'packages/box'; package.mkdir(parents=True); (package/'model.glb').write_bytes(box_file())
        (package/'model.json').write_text(json.dumps(dict(model_id='box', dimensions_m=(2*BOX).tolist(), asset=dict(file='model.glb', mesh_index=0), body_from_asset=dict(translation_m=[0, 0, 0], quaternion_xyzw=BOX_TURN))))
        (native/'world.json').write_text(json.dumps(dict(fps=fps, run_duration_s=case['seconds'], motion=radius)))
        if case['exposure']:
            (native/'sensor.json').write_text(json.dumps(dict(exposure_s=case['exposure'], electrons_of_mag_0=ZERO_E, star_limit_mag=6.0, settings=dict(blur_sigma_px=SIGMA, pedestal_counts=PEDESTAL, electrons_per_count=1.0, bit_depth=16, hand_over_px=[2.0, 4.0]))))
        rows, events = [], []
        for o in (1, 0):  # the table numbers observers by first appearance, not as the scenario does
            folder = run/f'capture/rendered/fleet/events/sat-{o}/event-000001'; frames = []
            for name in ('instance', 'sensor', 'rgb'):
                (folder/name).mkdir(parents=True)
            for frame in range(total):
                mask, image = self.draw(o, frame, fault, rng); labels = np.unique(mask[mask > 0])
                if not len(labels):
                    continue
                entry = dict(world_frame_index=frame, instance_mask=f'instance/{len(frames):06d}.png')
                Image.fromarray(np.stack([mask & 255, mask >> 8, mask*0], -1).astype(np.uint8)).save(folder/entry['instance_mask'], compress_level=1)
                if image is not None:
                    entry['sensor'] = f'sensor/{len(frames):06d}.png'; Image.fromarray(image).save(folder/entry['sensor'], compress_level=1)
                elif self.sky is not None:
                    entry['rgb'] = f'rgb/{len(frames):06d}.png'; Image.fromarray(self.picture).save(folder/entry['rgb'], compress_level=1)
                for k in labels:
                    y, x = np.nonzero(mask == k); rows.append((1 - o, frame, k, x.mean() + .5, y.mean() + .5, len(x), self.alone.get(k, len(x)), 30000))
                frames.append(entry)
            events.append(dict(observer_id=f'sat-{o}', directory=str(folder), frames=frames))
        table = np.array(rows, float); folder = run/'capture/measurements'; folder.mkdir()
        np.savez(folder/'measurements-000001.npz', **{n: table[:, i].astype(int if n not in 'uv' else float) for i, n in enumerate(('observer', 'frame', 'target', 'u', 'v', 'pixels', 'aux_pixels', 'brightness'))})
        (folder/'index.json').write_text(json.dumps(dict(observers=['sat-1', 'sat-0'], chunks=1))); (run/'capture/manifest.json').write_text(json.dumps(dict(status='completed', padding_frames=5, events=events)))


def test_independence():
    """The tool may not import the renderer, the sensor scene, the ideal layer or their readers. The one exception computes nothing: the shared progress line."""
    names = set()
    for node in (n for file in ('verify_image_geometry', 'image_geometry_stars', 'image_geometry_passages') for n in ast.walk(ast.parse((ROOT/f'tools/{file}.py').read_text(encoding='utf-8')))):
        if isinstance(node, ast.ImportFrom) and node.module == 'adapter.provenance' and [a.name for a in node.names] == ['progress']:
            continue
        names |= {a.name.split('.')[0] for a in node.names} if isinstance(node, ast.Import) else {(node.module or '.').split('.')[0]} if isinstance(node, ast.ImportFrom) else set()
    check('own_projection_code', names <= set(sys.stdlib_module_names) | {'numpy', 'PIL', 'tools'}, f'imports {sorted(names)}')


def test_star_directions():
    a = np.array(ASTROPY); table = dict(zip(('ra', 'dec', 'pm_ra', 'pm_dec', 'parallax'), a.T[1:6])); d = np.degrees(np.linalg.norm(star_tool.apparent(table, EPOCH, np.array(VELOCITY)) - a[:, 6:], axis=1))*3600
    check('star directions by sine and cosine agree with Astropy', d.max() < .1, f'{len(a)} stars, largest difference {d.max():.3f} arcsec')
    x = star_tool.precession('2100-01-01T12:00:00Z') @ [1, 0, 0]; check('precession', abs(math.degrees(math.atan2(-x[1], x[0]))*-3600/100 - 46.1) < .5 and abs(x[2]*206265/100 - 20.04) < .1, f'right ascension {math.degrees(math.atan2(x[1], x[0]))*36:.2f}, declination {x[2]*2062.65:.2f} arcsec/yr at the equinox')


def tamper(run, change, rejected=None):
    """Rewrite the measurement table of a run. change(columns) returns the rows to keep, and may edit the columns."""
    file = run/'capture/measurements/measurements-000001.npz'
    with np.load(file) as z:
        t = {k: z[k] for k in z.files}
    keep = change(t); np.savez(file, **{k: v[keep] for k, v in t.items()})
    if rejected is not None:
        m = json.loads((run/'capture/manifest.json').read_text()); m['orbit_usable_filter'] = dict(min_lit_frames=2, rejected_events=rejected); (run/'capture/manifest.json').write_text(json.dumps(m))


def test_records(folder):
    """Records that do not fit the theory must not pass (review of V2-16)."""
    def result(case, name, change, rejected=None):
        run = folder/f'records-{name}'; World(case).write(run, {}); tamper(run, change, rejected); return tool.check_run(run, quiet=True, catalogue=Path('none'))
    everything = lambda t: np.ones(len(t['frame']), bool)  # noqa: E731
    ok = result(WIDE, 'whole', everything); check('records: complete run has no failure', not ok['verdict']['failed'], str(ok['verdict']['failed']))
    for case in (WIDE, TELE):
        k = result(case, 'half-' + case['name'], lambda t: t['target'] > 2); check(f"records: {case['name']} with half of the targets deleted", k['verdict']['status'] == 'failed', str(k['verdict']['failed']))
    late = lambda t: (t['target'] != 1) | (t['frame'] > 40)  # noqa: E731
    k = result(WIDE, 'late-start', late, [dict(observer_id='sat-0', first_frame=20, last_frame=22, lit_frames=1)]); check('records: a rejected recording excuses only its own frames', k['verdict']['status'] == 'failed', str(k['verdict']['failed']))
    k = result(WIDE, 'one-gap', lambda t: (t['target'] != 1) | (t['frame'] != 50)); check('records: one missing frame is found', k['verdict']['status'] == 'failed', str(k['verdict']['failed']))
    k = result(WIDE, 'one-gap-rejected', lambda t: (t['target'] != 1) | (t['frame'] != 50), [dict(observer_id='sat-0', first_frame=50, last_frame=50, lit_frames=1)]); check('records: the same frame inside a rejected recording is explained', not k['verdict']['failed'], str(k['verdict']['failed']))

    for case in (WIDE, TELE):
        run = folder/f"no-images-{case['name']}"; World(case).write(run, {}); files = sorted(run.rglob('instance/*.png'))
        for file in files[::2]:
            file.unlink()
        v = tool.check_run(run, quiet=True, catalogue=Path('none'))['verdict']; check(f"records: {case['name']} with half of the images missing", v['status'] == 'failed' and v['parts']['targets']['verdict'] == 'failed', str(v['failed']))

        def moved(t):
            t['u'] = t['u'] + 50; return everything(t)
        v = result(case, 'moved-' + case['name'], moved)['verdict']; check(f"records: {case['name']} with the table's u 50 px off", v['status'] == 'failed' and v['parts']['targets']['verdict'] == 'failed', str(v['failed']))

    def shift(t):
        t['frame'] = t['frame'] + 2; return t['frame'] < TELE['seconds']*TELE['fps']
    k = result(TELE, 'shifted', shift); check('records: table two frames late', k['verdict']['status'] == 'failed', str(k['verdict']['failed']))


def test_not_in_images(folder):
    """A target that the table has but the stored images do not (review of PR 73)."""
    def erase(file, everything):
        a = np.asarray(Image.open(file)).copy(); a[(a[..., 0] == 1) | everything] = 0; Image.fromarray(a).save(file)

    def result(case, name, change):
        run = folder/f"absent-{case['name']}-{name}"; World(case).write(run, {}); file = run/'capture/manifest.json'; m = json.loads(file.read_text()); change(run, m); file.write_text(json.dumps(m))
        r = tool.check_run(run, quiet=True, catalogue=Path('none')); return r['verdict']['failed'], r['table_against_images'], r['verdict']['parts']['targets']['verdict']

    def one_target(run, m):
        for file in run.rglob('instance/*.png'):
            erase(file, False)

    def black(run, m):
        for file in sorted(run.rglob('instance/*.png'))[::2]:
            erase(file, True)

    def unlisted(run, m):
        for e in m['events']:
            e['frames'] = e['frames'][::2]

    def one_mask(run, m):
        erase(sorted(run.rglob('instance/*.png'))[20], True)

    def unclear(run, m):  # as tools/unclear_filter.py leaves it: images moved, rows kept
        e = m['events'].pop(0); old = Path(e['directory']); new = run/'_rejected'/old.relative_to(run/'capture'); new.parent.mkdir(parents=True); old.rename(new); m['unclear_rejected'] = [dict(e, directory=str(new))]

    def unclear_and_black(run, m):
        unclear(run, m); black(run/'capture', m)
    for case in (WIDE, TELE):
        for name, change in dict(one_target=one_target, black=black, unlisted=unlisted, one_mask=one_mask, unclear_and_black=unclear_and_black).items():
            failed, same, verdict = result(case, name, change); check(f"images: {case['name']} {name} is caught", 'not_in_images' in failed and verdict == 'failed' and same['rows_not_in_images'] > 0, f"{same['rows_not_in_images']} of {same['rows_in_table']} rows, {failed}")
        failed, same, _ = result(case, 'unclear', unclear); check(f"images: {case['name']} recordings moved by the unclear filter are excused", not failed and same['rows_not_in_images'] == 0 < same['rows_in_unclear_recordings'], f"{same['rows_in_unclear_recordings']} rows excused, {failed}")


def test_interrupted(folder):
    """A check that stops half-way must not leave an older result for the acceptance report, nor may an unreadable one stop that report."""
    run = folder/'interrupted'; World(WIDE).write(run, {}); file = run/'geometry-report.json'; command = [sys.executable, '-X', 'utf8', '-B', str(ROOT/'tools/verify_image_geometry.py'), '--run', str(run), '--workers', '1', '--catalogue', 'none']

    def again():
        return subprocess.run(command, capture_output=True, text=True, encoding='utf-8').returncode

    def acceptance():
        summarize_run.summarize(run); return (run/'acceptance-report.md').read_text(encoding='utf-8').split('## 7.')[1].split('## 8.')[0], json.loads((run/'acceptance-report.json').read_text(encoding='utf-8'))['image_geometry']
    code = again(); text, data = acceptance(); check('acceptance report shows a finished check', code == 0 and '| 目標位置 | 通過 |' in text and data['verdict']['failed'] == [], f'exit {code}')
    good = json.loads(file.read_text(encoding='utf-8')); image = sorted(run.rglob('instance/*.png'))[5]; whole = image.read_bytes(); image.write_bytes(whole[:len(whole)//2])
    code = again(); text, data = acceptance(); check('a check that crashes leaves no older result', code != 0 and not file.exists() and not (run/'geometry-report.md').exists() and (run/'geometry-report.previous.json').is_file() and '通過' not in text and data is None, f'exit {code}: {text.strip()[:80]}')
    for name, content in dict(other_fields=json.dumps({k: v for k, v in good.items() if k != 'passages'}), damaged=json.dumps(good)[:500], not_a_report='[]').items():
        file.write_text(content, encoding='utf-8'); text, data = acceptance(); check(f'acceptance report survives a geometry report: {name}', '無法使用' in text and '通過' not in text and data['status'] == 'unusable', text.strip()[:100])


def by_hand_again(text):
    """Repeat the first worked example from the numbers printed in the report, as a reader with a calculator would."""
    import re
    part = text.split('**範例 1')[1].split('**範例 2')[0]; vectors = [[float(x) for x in v.split(',')] for v in re.findall(r'\(([-\d.]+, [-\d.]+, [-\d.]+)\)', part)]; eye, target, line, right, down, ahead = vectors; f = float(re.search(r'= ([\d.]+) 像素', part)[1])
    size = [float(x) for x in re.findall(r'[uv] = ([\d.]+) \+', part)]; said = [float(x) for x in re.findall(r'\*\*([-\d.]+)\*\*', part)][-2:]; d = [b - a for a, b in zip(eye, target)]; dot = lambda a: sum(x*y for x, y in zip(a, d))  # noqa: E731
    axes = text.split('怎麼來**')[1].split('**範例')[0]; number = r'[-\d.e]+'; quads = [[float(x) for x in v.split(',')] for v in re.findall(rf'\(({number}, {number}, {number}, {number})\)', axes)]; w = [float(x) for x in re.search(rf'ω = \(({number}, {number}, {number})\)', axes)[1].split(',')]; t = float(re.search(r'經過 ([\d.]+) 秒', axes)[1])
    mine = matrix(quads[0]) @ turn(np.array(w)*t) @ matrix(quads[1])  # by matrices, from the scenario's attitude, rate and mounting as printed
    return np.abs(mine.T - [right, down, ahead]).max() < 2e-6 and max(abs(a - b) for a, b in zip(d, line)) < .002 and max(abs(size[i] + f*dot((right, down)[i])/dot(ahead) - said[i]) for i in (0, 1)) < .02


def main():
    began = time.monotonic(); test_independence(); test_star_directions(); no_table = Path('none')
    with tempfile.TemporaryDirectory() as folder:
        test_records(Path(folder)); test_not_in_images(Path(folder)); test_interrupted(Path(folder))
        for case in (SKY_V1, SKY):
            world = World(case)
            for fault, (how, want) in dict(none=({}, None), **SKY_FAULTS, **(dict(ghost=(dict(ghost=True), 'stars_extra')) if case is SKY_V1 else {})).items():
                run = Path(folder)/f"{case['name']}-{fault}"; world.write(run, how); r = tool.check_run(run, quiet=True, catalogue=no_table); k = r['stars']; failed = r['verdict']['failed']
                if want:
                    check(f"{case['name']}: {fault} is caught", want in failed, ', '.join(failed)); continue
                check(f"{case['name']}: correct run passes", not failed and k['expected'] > 300 and k['missing'] == 0 and k['extra'] == 0 and k['position']['p99_px'] < .5, f"{k['matched']} of {k['expected']} stars, {k['extra']} extra, {k.get('position')} {failed}")
                check(f"{case['name']}: angles between stars", k['pairs']['count'] > 300 and k['pairs']['median_arcsec'] < 60, str(k['pairs'])); check(f"{case['name']}: deliberate mistakes are visible in this run", all(x['caught'] for x in k['sensitivity']), str({x['name']: (x['median_px'], x['max_px'], x['caught']) for x in k['sensitivity']}))
                if case is SKY:
                    check('brightness follows the magnitude', abs(k['brightness']['slope'] + .4) < .01 and abs(k['brightness']['light_of_expected'] - 1) < .03, str(k['brightness']))
        for case in (WIDE, TELE, FAST):
            world = World(case); name = case['name']
            for fault, how in dict(none={}, **FAULTS).items():
                if fault == 'attitude' and case is FAST:
                    continue  # 0.1 degree is 0.12 pixel here: no camera like this could show it
                run = Path(folder)/f'{name}-{fault}'; world.write(run, how); r = tool.check_run(run, workers=0, quiet=True, catalogue=no_table); s = r['systematic']; text = ', '.join(r['verdict']['failed'])
                if fault != 'none':
                    if case is TELE and fault == 'attitude':
                        k = tool.check_run(run, quiet=True, catalogue=no_table, reference=Path(folder)/'reference')['reference']; check('disagrees with the reference when turned', k['status'] == 'failed', str(k['median_shift_px']))
                    want = dict(attitude='shift', late='time', half_pixel='shift', swapped='swapped')[fault]
                    check(f'{name}: {fault} is caught', r['verdict']['status'] == 'failed' and want in r['verdict']['failed'], f"failed on: {text}; shift {s['shift_px']}, {s['time_frames']} frames late")
                    continue
                kinds = {k: v['count'] for k, v in r['position'].items()}; failed = r['verdict']['failed']; point = r['position'].get('point') or r['position']['streak']; e = r['edges']
                check(f'{name}: correct run passes', not failed and r['verdict']['status'] == 'incomplete' and r['verdict']['not_measured'] == ['stars'], f"{kinds}, p99 {point['p99_px']:.3f} px {text} {r['passages']['results']}")
                check(f'{name}: entry and exit', e['count'] >= 6 and e['within_1_frame'] + e['explained'] == e['count'] and world.crossed(r['crossings']), f"{e['count']} crossings, {e['within_1_frame']} within one frame, {e['causes']} explained")
                check(f'{name}: every deliberate mistake is visible in this run', all(x['caught'] or x['size_px'] < .25 for x in r['sensitivity']), str({x['name']: x['caught'] for x in r['sensitivity']}))
                if case is TELE:
                    large = Path(folder)/'reference'; World(LARGE).write(large, {}); k = tool.check_run(run, quiet=True, catalogue=no_table, reference=large)['reference']; check('agrees with a reference in more pixels', k['status'] == 'passed' and k['count'] > 80 and k['pixels_per_pixel'] == 2, str(k))
                check(f'{name}: fits into the acceptance report', '目標位置' in '\n'.join(tool.section({k: v for k, v in r.items() if k != 'crossings'})))
                if case is WIDE:
                    check('a target behind another is left out', r['not_measured']['partly_hidden'] > 0, str(r['not_measured'])); d = r['position_from_outline_middle']; check('outline of the 3D model', d['point']['p99_px'] < 1e-6 and d['outline']['p99_px'] < 1e-6 < .5 < r['position']['outline']['median_px'], f"p99 from its middle: point {d['point']['p99_px']} px, outline {d['outline']['p99_px']} px; from the centre of mass: {point['p99_px']}, {r['position']['outline']['p99_px']} px")
                if case is TELE:
                    k = r['streak']; check('streak length and direction', k['count'] > 40 and k['median_theory_px'] > 1.5 and abs(k['median_error_px']) < .1 and k['p95_abs_error_px'] < .4 and k['p95_angle_deg'] < 5, str(k))
                if case is WIDE:
                    md = run/'geometry-report.md'; out = subprocess.run([sys.executable, '-X', 'utf8', '-B', str(ROOT/'tools/verify_image_geometry.py'), '--run', str(run), '--workers', '2'], capture_output=True, text=True, encoding='utf-8')
                    check('command line', out.returncode == 0 and by_hand_again(md.read_text(encoding='utf-8')) and '100%' in out.stdout + out.stderr and '像素誤差' in md.read_text(encoding='utf-8') and json.loads((run/'geometry-report.json').read_text(encoding='utf-8'))['verdict']['status'] == 'incomplete', out.stderr[-600:] if out.returncode else '')
    print(f'{time.monotonic() - began:.0f} s'); print('image geometry: ' + ('FAIL ' + ', '.join(FAILED) if FAILED else 'all checks passed')); return bool(FAILED)


if __name__ == '__main__':
    raise SystemExit(main())
