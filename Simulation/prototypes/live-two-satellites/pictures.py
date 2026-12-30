"""THROW-AWAY prototype (#159): the prepared world. A fixed span of time with the pictures of every observing satellite, on disk.

    python -B pictures.py --out <folder> --satellites 4 --from 4.5 --hours 0.25 [--every 10] [--workers 2] [--estimate]

Satellites are chosen by VIEWING GEOMETRY only (no orbit result): the best pair by pick_pair.py's rule, then one by one the satellite
that adds most objects with 3 passes or more (seen by two satellites at least), then most passes, within the first --choose-hours hours.
EVERY satellite gets a picture at EVERY time of the span, stars only when no target is there; the truth plays no part in that.
--events-only (for long spans) prepares only the stretches with an object in view (decided with the truth) plus 8 earlier pictures;
false alarms in the other pictures are then NOT tested.
The size on disk and the time are estimated first from a few rendered pictures. Satellites already written are kept (rerun to resume).
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
import itertools
import json
import multiprocessing as mp
from pathlib import Path
import pickle
import shutil
import struct
import sys
import time
from types import SimpleNamespace
import zlib

HERE = Path(__file__).resolve().parent
SIM = HERE.parents[1]
sys.path[:0] = [str(HERE), str(SIM), str(SIM/'tools'), str(HERE.parent/'rolling-catalogue')]
import numpy as np  # noqa: E402

from adapter import sensor_model, sensor_scene  # noqa: E402
from blocks.trajectory_reader import TrajectoryReader, write_trajectory  # noqa: E402
from od import data, star_removal  # noqa: E402
import pick_pair  # noqa: E402
import score_m1_sensor  # noqa: E402
import world as rolling_world  # noqa: E402

FPS = 10
PAD_S, MERGE_S = 1, 12          # empty seconds before and after a sighting; shorter empty stretches are prepared too
NOTE_EVERY = 100
MAIN = SIM / 'outputs'


def segments(sight, seconds):
    """[first second, end) of the stretches in which there is an object in view."""
    out = []
    for t in np.unique(sight[:, 0]):
        a, b = max(0, int(t) - PAD_S), min(seconds, int(t) + 1 + PAD_S)
        if out and a - out[-1][1] <= MERGE_S:
            out[-1][1] = b
        else:
            out.append([a, b])
    return out


def choose(sight, n, seconds):
    """sight: rows [second, observer, object]. -> n observers, best first. Viewing geometry only."""
    order = np.lexsort((sight[:, 0], sight[:, 2], sight[:, 1])); t, cam, who = sight[order, 0], sight[order, 1], sight[order, 2]
    s = pick_pair.spans(dict(t=t, camera=cam, who=who), seconds)

    def score(group):
        spans, by = {}, {}
        for c in group:
            for w, x in s.get(c, {}).items():
                spans.setdefault(w, []).extend(x); by[w] = by.get(w, 0) + 1
        two = min(2, len(group))                                        # seen by at least two of them, as in pick_pair.py
        return sum(data.count_spans(sorted(x)) >= 3 and by[w] >= two for w, x in spans.items()), sum(map(len, spans.values()))
    cameras = sorted(int(c) for c in np.unique(cam))
    group = [cameras[0]] if n < 1 or len(cameras) < 2 else list(max(itertools.combinations(cameras, 2), key=score))
    while len(group) < n:
        rest = [c for c in cameras if c not in group]
        if not rest:
            break
        group.append(max(rest, key=lambda c: score(group + [c])))
    return group[:n]


def settings_for(camera):
    return sensor_model.settings(dict(sensor_model.profile_settings(camera), mesh_calibration=None, noise=True))


def star_table(stars, s, camera, epoch):
    limit = sensor_model.Sensor(camera, s).limiting_magnitude(1.0)
    with np.load(stars) as z:
        if float(z['limit']) < limit or str(z['epoch']) != epoch:
            raise SystemExit('star table of another world')
        k = z['vmag'] <= limit
        return z['direction'][k], z['vmag'][k]


def pack(image):
    """Lossless: high bytes and low bytes apart, then deflate."""
    return zlib.compress(image.reshape(-1).view(np.uint8).reshape(-1, 2).T.tobytes(), 1)


def unpack(blob, shape):
    return np.frombuffer(zlib.decompress(blob), np.uint8).reshape(2, -1).T.copy().view(np.uint16).reshape(shape)


class Satellite:
    """Reads one satellite's prepared pictures. index rows: [frame, offset, length, stretch, warm]."""

    def __init__(self, folder, k, meta):
        self.path = Path(folder)/f'sat-{meta["satellites"][k]:02d}.pic'; self.shape = tuple(meta['shape'])
        index = np.array(json.loads(self.path.with_suffix('.json').read_text(encoding='utf-8')), np.int64).reshape(-1, 5)
        self.main = {int(f): (int(o), int(n), int(s)) for f, o, n, s, warm in index if not warm}
        self.warm = {}
        for f, o, n, s, warm in index:
            if warm:
                self.warm.setdefault(int(s), []).append((int(f), int(o), int(n)))
        self.stretches = {}                                             # stretch -> [first frame, last frame]
        for f, (_, _, s) in sorted(self.main.items()):
            self.stretches.setdefault(s, [f, f])[1] = f
        self.file = None

    def read(self, offset, length):
        if self.file is None:
            self.file = open(self.path, 'rb')
        self.file.seek(offset); d = pickle.loads(self.file.read(length)); d['image'] = unpack(d['image'], self.shape)   # our own files only
        return d


class Renderer:
    """The camera of one satellite (simulator side)."""

    def __init__(self, job, observer):
        self.scene = sensor_scene.SensorScene(job['scenario'], job['trajectory'], dict(settings=job['settings'], mesh_sphere_albedo={}), *job['stars'], observer=observer)
        self.observer, self.q = observer, self.scene.sensor; self.index = {int(i): k for k, i in enumerate(self.scene.geo.ids)}

    def record(self, frame):
        q = self.q; light, records = self.scene.light(self.observer, frame); image = q.counts(q.expose(light, (self.observer, frame)))
        inside = [t for t in records if 0 <= t['u'] < q.width and 0 <= t['v'] < q.height]
        if any(t['diameter_px'] >= self.scene_hand_over for t in inside):
            raise ValueError('a target is wide enough to need Unreal')
        r, bodies = score_m1_sensor.bodies_at(self.scene, self.observer, frame)
        return dict(frame=frame, image=pack(image), r=r, bodies=bodies, truth=[(self.index[t['instance_id']], t['u'], t['v'], t['mag']) for t in inside if t['electrons'] > 0])


def frames_of(windows, every):
    """[(frame, stretch, warm)] in the order they are used."""
    out = []
    for s, (a, b) in enumerate(windows):
        frames = list(range(a*FPS + (-a*FPS % every), b*FPS, every))
        if frames:
            out += [(f, s, 1) for f in star_removal.remembered(a*FPS, 0, 10, FPS)] + [(f, s, 0) for f in frames]
    return out


def note(path, index):
    """The index of a half-written file, swapped in whole."""
    beside = path.with_suffix('.tmp'); beside.write_text(json.dumps(index), encoding='utf-8'); beside.replace(path)


def written(part, log, frames):
    """Index rows of a half-written file that can be kept: the first pictures wanted, all of them inside the file."""
    if not (part.is_file() and log.is_file()):
        return []
    index = json.loads(log.read_text(encoding='utf-8')); size = part.stat().st_size
    same = len(index) <= len(frames) and all((r[0], r[3], r[4]) == tuple(x) and r[1] + r[2] <= size for r, x in zip(index, frames))
    return index if same else []


def render_one(job, k):
    """One satellite's file. Every NOTE_EVERY pictures the index is written beside it, so a stopped run goes on from there."""
    out = Path(job['out']); path = out/f'sat-{job["satellites"][k]:02d}.pic'
    if path.with_suffix('.json').is_file():
        return k, 0, 0.
    clock = time.perf_counter(); frames = frames_of(job['windows'][k], job['every']); part = path.with_suffix('.part'); log = path.with_suffix('.log')
    index = written(part, log, frames); kept = len(index); renderer = None
    with open(part, 'r+b' if index else 'wb') as f:
        if index:
            f.truncate(index[-1][1] + index[-1][2]); f.seek(0, 2)
        for frame, stretch, warm in frames[kept:]:
            if renderer is None:
                renderer = Renderer(job, k); renderer.scene_hand_over = job['settings']['hand_over_px'][0]
            blob = pickle.dumps(renderer.record(frame), protocol=4); index.append([frame, f.tell(), len(blob), stretch, warm]); f.write(blob)
            if len(index) % NOTE_EVERY == 0:
                f.flush(); note(log, index)
    part.replace(path); note(path.with_suffix('.json'), index); log.unlink(missing_ok=True)
    return k, len(index) - kept, time.perf_counter() - clock


def take_over(old, out, satellites, t0, t1, every, scenario):
    """Copies the pictures of a shorter COMPLETE set that starts at the same time (same satellites, rate and world) as the beginning of
    this set's files; render_one() then goes on after them. A set that does not fit is not used. -> satellites taken over."""
    try:
        meta = json.loads((old/'meta.json').read_text(encoding='utf-8'))
    except OSError:
        print(f'nothing to reuse: no finished set in {old}'); return 0
    if not (meta.get('complete') and meta['satellites'] == satellites and meta['t0'] == t0 and meta['t1'] <= t1 and meta['every'] == every and meta['scenario'] == json.loads(json.dumps(scenario))):
        print(f'nothing to reuse: {old} is another set'); return 0
    count = 0
    for c in satellites:
        source = old/f'sat-{c:02d}.pic'; path = out/source.name
        if path.with_suffix('.json').is_file() or path.with_suffix('.log').is_file():
            continue                                              # done, or already going on here
        shutil.copyfile(source, path.with_suffix('.part')); note(path.with_suffix('.log'), json.loads(source.with_suffix('.json').read_text(encoding='utf-8'))); count += 1
    print(f'reused: {count} satellites up to {meta["t1"]/3600:g} h from {old}', flush=True)
    return count


def main():
    q = argparse.ArgumentParser(); q.add_argument('--out', type=Path, required=True); q.add_argument('--satellites', type=int, default=2); q.add_argument('--from', dest='start', type=float, default=0.)
    q.add_argument('--hours', type=float, default=0.25); q.add_argument('--every', type=int, default=10, help='of the 10 Hz camera clock: 10 = 1 picture a second, 1 = 10 a second'); q.add_argument('--choose-hours', type=float, default=6.)
    q.add_argument('--world', type=Path, default=MAIN/'dev-world-1'); q.add_argument('--stars', type=Path, default=MAIN/'stars-v12.npz'); q.add_argument('--workers', type=int, default=1); q.add_argument('--max-gb', type=float, default=5.); q.add_argument('--keep-free', type=float, default=5., help='GB that must stay free on the disk'); q.add_argument('--events-only', action='store_true'); q.add_argument('--reuse', type=Path, help='a finished complete set with the same start: its pictures are copied, not rendered again'); q.add_argument('--estimate', action='store_true'); a = q.parse_args()
    clock = time.time(); sc = json.loads((a.world/'scenario.json').read_text(encoding='utf-8'))
    if {v for k, v in sc.items() if 'seed' in k} & rolling_world.FORBIDDEN or sc.get('seed') != 1:
        raise SystemExit('only development world 1')
    t0, t1 = round(a.start*3600), round((a.start + a.hours)*3600); look = round(a.choose_hours*3600); seconds = max(t1, look)
    reader = TrajectoryReader(a.world/'native/trajectory.bin'); first = np.array(reader.states[0]); reader.close(); N = len(sc['objects'])
    states = rolling_world.motion(first, seconds + 60); rows = rolling_world.piece((sc, states, 0, 0, seconds, seconds)); index = {int(o['instance_id']): k for k, o in enumerate(sc['objects'])}
    sight = np.c_[rows[:, :2], [index[int(i)] for i in rows[:, 2]]].astype(int)
    chosen = choose(sight, a.satellites, look); n = len(chosen); print(f'satellites {chosen} (by viewing geometry, first {a.choose_hours:g} h), {time.time() - clock:.0f} s', flush=True)
    keep = [*range(N), *(N + k for k in chosen), len(first) - 2, len(first) - 1]; sc = dict(sc, observers=[sc['observers'][k] for k in chosen]); states = states[:, keep]
    mine = np.concatenate([np.c_[x[:, 0], np.full(len(x), k), x[:, 2]] for k, x in enumerate(sight[sight[:, 1] == c] for c in chosen)]).astype(int); mine = mine[mine[:, 0] < t1]
    windows = [[[max(x, t0), y] for x, y in segments(mine[mine[:, 1] == k], t1) if y > t0] if a.events_only else [[t0, t1]] for k in range(n)]
    camera = sc['observers'][0]['camera']; settings = settings_for(camera); stars = star_table(a.stars, settings, camera, sc['epoch_utc'])
    a.out.mkdir(parents=True, exist_ok=True); asked = json.dumps([chosen, t0, t1, a.every] + ([] if a.events_only else ['complete'])); mark = a.out/'asked.json'
    if mark.is_file() and mark.read_text(encoding='utf-8') != asked:
        raise SystemExit(f'{a.out} holds another set {mark.read_text(encoding="utf-8")}: give another folder')
    mark.write_text(asked, encoding='utf-8'); trajectory = a.out/'trajectory.bin'; write_trajectory(trajectory, states, 10., 10.*(len(states) - 1))
    job = dict(out=str(a.out), scenario=sc, trajectory=trajectory, settings=settings, stars=stars, satellites=chosen, windows=windows, every=a.every)
    counts = [len(frames_of(w, a.every)) for w in windows]; total = sum(counts)
    if not total:
        raise SystemExit('nothing is in view of these satellites in this span')
    k = int(np.argmax(counts)); renderer = Renderer(job, k); renderer.scene_hand_over = settings['hand_over_px'][0]; sample = frames_of(windows[k], a.every); t = time.perf_counter()
    bytes_each = np.mean([len(pickle.dumps(renderer.record(sample[i][0]), protocol=4)) for i in (0, len(sample)//2, len(sample) - 1)]); ms = (time.perf_counter() - t)/3*1e3
    gb = total*bytes_each/1e9; free = shutil.disk_usage(a.out).free/1e9
    print(f'estimate: {total} pictures, {bytes_each/1e6:.2f} MB each, {gb:.2f} GB (free {free:.0f} GB); {ms:.0f} ms a picture, about {total*ms/1e3/a.workers/60:.1f} min with {a.workers} workers', flush=True)
    if a.estimate:
        return
    have = sum(p.stat().st_size for p in a.out.glob('sat-*.p*'))/1e9          # written by an earlier, stopped run
    if gb > a.max_gb or gb - have > free - a.keep_free:
        raise SystemExit(f'too large: {gb:.0f} GB wanted, --max-gb {a.max_gb:g}, {free:.0f} GB free of which {a.keep_free:g} must stay')
    if a.reuse:
        take_over(a.reuse, a.out, chosen, t0, t1, a.every, sc)
    if a.workers > 1:
        with ProcessPoolExecutor(a.workers, mp_context=mp.get_context('spawn')) as pool:
            for k, count, sec in pool.map(render_one, [job]*n, range(n)):
                print(f'satellite {chosen[k]}: {count} pictures, {sec:.0f} s', flush=True)
    else:
        for k in range(n):
            k, count, sec = render_one(job, k); print(f'satellite {chosen[k]}: {count} pictures, {sec:.0f} s', flush=True)
    np.save(a.out/'sight.npy', mine)
    size = sum(p.stat().st_size for p in a.out.glob('sat-*.pic'))
    meta = dict(world='dev-world-1', complete=not a.events_only, satellites=chosen, every=a.every, t0=t0, t1=t1, choose_hours=a.choose_hours, objects=N, shape=[int(renderer.q.height), int(renderer.q.width)], scenario=sc, stars=str(a.stars), pictures=total, bytes=size)
    (a.out/'meta.json').write_text(json.dumps(meta), encoding='utf-8'); print(f'{total} pictures, {size/1e9:.2f} GB in {a.out}, {time.time() - clock:.0f} s')


if __name__ == '__main__':
    main()
