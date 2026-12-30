"""One block of images of the image chain: compose, run M1, keep the spots and drop the images. Runs in worker processes.

The simulator's side of run_image_chain.py: it knows the truth and writes it next to the spots, in columns only the scorer reads.
M1 gets the image, the camera, the camera's own state, the star catalogue and earlier images of the same camera, nothing else.
Changing this file, M1 or the sensor model makes parts of an earlier run invalid (run_image_chain.SOURCES).

Earlier images: a camera that has been running since the start of the time window, whatever the frame plan left out. A block makes the
ones it needs again, so blocks can be made in any order, by any process, and after an interruption. A process that goes on with the
same camera keeps them: they follow from the time alone, so the result is the same.
"""
from pathlib import Path

import numpy as np

from adapter import sensor_scene
from od import detections, m1, star_removal
from tools import score_m1_sensor

TRUTH_COLUMNS = ('observer', 'frame', 'instance_id', 'u', 'v', 'mag', 'electrons', 'streak_px')      # then hit, du, dv, sigma_px per noise setting
FIXED_COLUMNS = ('observer', 'frame', 'x', 'y', 'z', 'sigma_rad', 'u_px', 'v_px', 'counts')         # lights that stand still among the stars but are in no catalogue

_WORK = {}


def told_catalogue(stars, flux, error):
    """What M1 is told: (directions, counts). error: RMS magnitude error, share of stars that are missing; the same for every image."""
    rng = np.random.default_rng(77); wrong = rng.normal(0, 1, len(flux)) * error[0]; keep = rng.random(len(flux)) >= error[1]
    return stars[keep], (flux * 10**(-0.4 * wrong))[keep]


def setup(world, scenario, stars, vmag, sensors, removal, start, every, observer=0):
    """removal: settings['star_removal']; start, every: the time grid of the images; observer: one that has the kind of camera to simulate."""
    scenes = {name: sensor_scene.SensorScene(scenario, Path(world) / 'native/trajectory.bin', dict(settings=s, mesh_sphere_albedo={}), stars, vmag, observer=observer)
              for name, s in sensors.items()}
    _WORK.update(scenes=scenes, both=removal['method'] == 'both', start=start, every=every, told={name: told_catalogue(s.stars, s.star_e / s.sensor.gain, removal['catalogue_error']) for name, s in scenes.items()},
                 optics={name: star_removal.Optics(q.f, q.f, q.width / 2, q.height / 2, q.sigma, q.gain, q.top) for name, q in ((n, s.sensor) for n, s in scenes.items())})


def compose(scene, observer, frame):
    """(light without noise, targets inside the image)"""
    q = scene.sensor; light, records = scene.light(observer, frame); in_view = [t for t in records if 0 <= t['u'] < q.width and 0 <= t['v'] < q.height]
    if any(t['diameter_px'] >= q.settings['hand_over_px'][0] for t in in_view):
        raise ValueError(f'camera {observer}, frame {frame}: a target is wide enough to be drawn by Unreal; use a rendered run')
    return light, in_view


class Memory:
    """The earlier images of one camera, for every noise setting."""

    def __init__(self, scenes, optics, observer):
        self.scenes, self.observer, self.last = scenes, observer, -1; self.sky = {name: star_removal.SkyMemory(o) for name, o in optics.items()}

    def add(self, frame, images):
        scene = next(iter(self.scenes.values())); r, bodies = score_m1_sensor.bodies_at(scene, self.observer, frame); self.last = frame
        for name, image in images.items():
            self.sky[name].add(image, r, frame / scene.fps, bodies)

    def before(self, frame):
        """Bring it to the state in which `frame` is searched. Frames come in rising order."""
        scene = next(iter(self.scenes.values())); fps = scene.fps; wanted = star_removal.remembered(frame, _WORK['start'], _WORK['every'], fps)
        for f in wanted:
            if f > self.last:
                light, _ = compose(scene, self.observer, f); self.add(f, {name: s.sensor.counts(s.sensor.expose(light, (self.observer, f))) for name, s in self.scenes.items()})
        for sky in self.sky.values():       # an image full of a bright body is not kept, and must not leave an older one in its place
            while sky.frames and (not wanted or sky.frames[0].t < (wanted[0] - 0.5) / fps):
                sky.frames.popleft()
        return frame in star_removal.remembered(frame + 1, _WORK['start'], _WORK['every'], fps)


def search(name, scene, observer, frame, image, memory):
    """M1 with what a real system would know."""
    r, bodies = score_m1_sensor.bodies_at(scene, observer, frame); stars, flux = _WORK['told'][name]
    if memory:
        return star_removal.by_both(image, r, frame / scene.fps, _WORK['optics'][name], stars, flux, memory.sky[name], bodies)
    return score_m1_sensor.spots_of(scene.sensor, image, r, stars=stars, bodies=bodies, star_flux=flux)


def block(path, images):
    """Compose and search one block of images; writes one file."""
    scenes = _WORK['scenes']; first = next(iter(scenes.values())); found = {name: [] for name in scenes}; fixed = {name: [] for name in scenes}; truth, counts, memory = [], [], _WORK.pop('memory', None)
    if memory is not None and len(images) and (memory.observer != images[0, 0] or memory.last > images[0, 1]):
        memory = None
    for observer, frame, reason in images.tolist():
        light, in_view = compose(first, observer, frame); keep_it = False
        if _WORK['both']:
            if memory is None or memory.observer != observer:
                memory = Memory(scenes, _WORK['optics'], observer)
            keep_it = memory.before(frame)
        seen = [t for t in in_view if t['electrons'] > 0]; made = {}
        rows = [[observer, frame, t['instance_id'], t['u'], t['v'], t['mag'], t['electrons'], t['streak_px']] for t in seen]; false = []
        for name, scene in scenes.items():
            made[name] = scene.sensor.counts(scene.sensor.expose(light, (observer, frame))); s = search(name, scene, observer, frame, made[name], memory)
            keep = s['kind'] == m1.TARGET       # not EDGE: a spot cut by the border has a biased position; not FIXED: marked, not used (user, 2026-12-26)
            found[name].append(np.column_stack([np.full(keep.sum(), observer), np.full(keep.sum(), frame), s['direction'][keep], s['sigma_rad'][keep]]))
            still = s['kind'] == star_removal.FIXED; fixed[name].append(np.column_stack([np.full(still.sum(), observer), np.full(still.sum(), frame), s['direction'][still], *(s[k][still] for k in ('sigma_rad', 'u', 'v', 'flux'))]))
            matched, alarms = score_m1_sensor.compare(s, [(t['instance_id'], t['u'], t['v'], t['mag'], t['electrons'], t['streak_px']) for t in seen], ())
            false.append(alarms)
            for row, x in zip(rows, matched):
                row += [x[3], *x[4:7]]
        if keep_it:
            memory.add(frame, made)
        truth += rows; counts.append([observer, frame, reason, *false])
    _WORK['memory'] = memory; width = len(TRUTH_COLUMNS) + 4 * len(scenes)
    detections.save(path, truth=np.array(truth, float).reshape(-1, width), images=np.array(counts, np.int64), **{f'spots_{name}': np.concatenate(x) for name, x in found.items()},
                    **{f'fixed_{name}': np.concatenate(x) for name, x in fixed.items()})


def blocks(jobs):
    """Consecutive blocks in one process, so that the earlier images of the camera are made once and not for every block."""
    for job in jobs:
        block(*job)
    return len(jobs)


def gpu_blocks(jobs):
    """The same on the graphics card (tools/image_spots_gpu.py)."""
    if 'gpu' not in _WORK:
        from tools import image_spots_gpu
        _WORK['gpu'] = image_spots_gpu.Maker()
    return sum(_WORK['gpu'].blocks(jobs))
