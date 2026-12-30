"""THROW-AWAY prototype (#159): N observing satellites (the simulator's pictures, PREPARED on disk by pictures.py), one catalogue kept
up to date while you watch, until the prepared pictures end.

Each satellite reads its next picture; on board (onboard.py): M1 -> M2 -> when a pass is over, M3. Only finished tracklets with their
candidates reach the shared catalogue (rolling-catalogue/catalogue.py, unchanged); new objects are searched for in a second process (M4).
The truth is read ONLY to draw the score (which object a track really was, how far an orbit is off). Production code is imported, unchanged.
"""
import base64
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import pickle
import io
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import sys
import signal
import threading
import time
from types import SimpleNamespace

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
HERE = Path(__file__).resolve().parent
SIM = HERE.parents[1]
sys.path[:0] = [str(SIM), str(HERE.parent/'rolling-catalogue')]
import numpy as np  # noqa: E402
import catalogue as rolling  # noqa: E402  (installs J2 in M3 to M5 of this process and of every child)
from catalogue import Catalogue, Pass, bound, radius95, refit  # noqa: E402
import world as rolling_world  # noqa: E402
from adapter import sensor_scene  # noqa: E402
from blocks.trajectory_reader import TrajectoryReader  # noqa: E402
from od import data, m1, m4, m5, native, orbit, star_removal  # noqa: E402
from onboard import OnComputer
import pictures  # noqa: E402
from lookback import Lookback  # noqa: E402

FPS = 10                        # of the camera clock; a set may hold only every k-th picture
MERGE_S = 12                    # in a longer stretch with no picture of any satellite the page shows a skip
SAVE_S = 10                     # wall seconds between two saves
two_body = rolling.j2.two_body


def name(c):
    return '甲乙丙丁戊己庚辛壬癸'[c] if c < 10 else str(c + 1)


def watch_parent():
    """A child process ends when its parent is gone, however the parent ended: nothing is left behind."""
    parent = mp.parent_process()
    if parent:
        threading.Thread(target=lambda: (parent.join(), os._exit(1)), daemon=True).start()


# ---------------------------------------------------------------- a kept catalogue
def load_state(path):
    """A file of save() or of prepare.py (no 'history': made from ideal measurements up to 'until'). Our own pickle files only.
    If the file cannot be read, the one before it (.bak) is used."""
    path = Path(path); bak = path.with_suffix('.bak')
    try:
        d = pickle.loads(path.read_bytes())
    except (OSError, EOFError, pickle.UnpicklingError):
        if not bak.is_file():
            raise
        d = pickle.loads(bak.read_bytes())
    d.setdefault('history', [[0, d['until'], 'ideal']]); d.setdefault('passes_said', [dict(who=int(x)) for x in d['catalogue'].who]); d.setdefault('false_tracks', 0); d.setdefault('fed', set()); d['catalogue'].__dict__.setdefault('joins', [])
    return d


def state_exists(path):
    return bool(path) and (Path(path).is_file() or Path(path).with_suffix('.bak').is_file())


def write_state(path, d):
    """Written beside it first, then swapped in; the file before is kept as .bak."""
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True); part = path.with_suffix('.part'); part.write_bytes(pickle.dumps(d))
    if path.is_file():
        os.replace(path, path.with_suffix('.bak'))
    os.replace(part, path)


def majority(votes, n, nothing):
    """The object that more than half of ALL samples of a track agree on, else `nothing`."""
    if len(votes):
        count = np.bincount(votes)
        if count.max() > n/2:
            return int(count.argmax())
    return nothing


# ---------------------------------------------------------------- the prepared world (simulator side)
def load_world(folder):
    """What pictures.py wrote."""
    folder = Path(folder); meta = json.loads((folder/'meta.json').read_text(encoding='utf-8')); sc = meta['scenario']
    reader = TrajectoryReader(folder/'trajectory.bin'); states = np.array(reader.states); reader.close()
    settings = pictures.settings_for(sc['observers'][0]['camera']); stars = pictures.star_table(meta['stars'], settings, sc['observers'][0]['camera'], sc['epoch_utc'])
    return SimpleNamespace(folder=folder, meta=meta, scenario=sc, path=folder/'trajectory.bin', states=states, settings=settings, stars=stars, N=meta['objects'], satellites=meta['satellites'],
                           every=meta['every'], t0=meta['t0'], t1=meta['t1'], sight=np.load(folder/'sight.npy'))


class Camera:
    """One observing satellite: its pictures from disk, what runs on board (the replaceable part) and the truth of its open pass for the score."""

    def __init__(self, world, k, board):
        self.k, self.board, self.pictures = k, board, pictures.Satellite(world.folder, k, world.meta); self.truth, self.stretch = [], -1
        self.states = data.ObserverStates(10., world.states[:, [world.N + k]])

    def step(self, frame, rate, table, view, show):
        """One picture: warm up first if a stretch starts, close the tracks if it ends. Touches only this satellite's own data."""
        clock = time.perf_counter(); offset, length, stretch = self.pictures.main[frame]; t = frame/FPS
        if stretch != self.stretch:
            self.stretch, self.truth = stretch, []; self.board.start_stretch()
            earlier = self.pictures.warm.get(stretch, []) if frame == self.pictures.stretches[stretch][0] else [(f, *self.pictures.main[f][:2]) for f in range(frame - 8*FPS, frame, FPS) if f in self.pictures.main]
            for f, o, n in earlier:
                d = self.pictures.read(o, n); self.board.remember(d['image'], d['r'], f/FPS, d['bodies'])
        d = self.pictures.read(offset, length); since = getattr(self.board, 'since', None); self.truth = [x for x in self.truth if since is None or x[0] >= since - 1] + [(t, *y) for y in d['truth']]; read_ms = 1e3*(time.perf_counter() - clock)
        s, tracks, done, ms = self.board.picture(d['image'], d['r'], t, d['bodies'], self.states, rate)
        if frame == self.pictures.stretches[stretch][1]:
            done = done + self.board.end_stretch(self.states, rate)
        a = time.perf_counter(); jpeg = None
        if view:                                                            # every satellite has a picture; all but the first --show small
            from PIL import Image
            f = io.BytesIO(); picture = Image.fromarray(table[d['image']])
            width = view if show else min(view, 320)
            if width < picture.width:
                picture = picture.reduce(picture.width//width)
            picture.save(f, 'JPEG', quality=70); jpeg = f.getvalue()
        k = s['kind'] == m1.TARGET; here = np.array([(u, v) for _, u, v, _ in d['truth']]).reshape(-1, 2)
        false = int(sum(not len(here) or np.hypot(here[:, 0] - u, here[:, 1] - v).min() > 5 for u, v in zip(s['u'][k], s['v'][k])))      # score only
        return dict(sky=dict(pictures=1, empty=int(not len(here)), lights=int(k.sum()), false_lights=false, false_on_empty=false if not len(here) else 0), image=jpeg, uv=np.c_[s['u'][k], s['v'][k]], stars=int((s['kind'] == m1.STAR).sum()), tracks=tracks, done=done, stretch=stretch, ms=dict(ms, read=read_ms, encode=1e3*(time.perf_counter() - a)))


# ---------------------------------------------------------------- new objects (own process)
def child():
    """The search process: Ctrl+C is for the engine, which saves; this one only ends with it."""
    signal.signal(signal.SIGINT, signal.SIG_IGN); watch_parent()


def ready():
    return time.time()


_finder = None                  # lives in the search process and remembers which pairs it has already tried


def find_new(start, new, pool, now):
    """New objects among the passes that fit no known orbit: the search of long-lookback (PR 160, copied to lookback.py). `new`: passes from number `start` on.
    -> [(members, state at now, covariance)], after the same refit and limit as before."""
    global _finder
    clock = time.perf_counter()
    if _finder is None:
        _finder = Lookback([])
    assert len(_finder.x) == start; _finder.x.extend(new); found = _finder.find(pool, now); out = []
    if found:
        starts = []
        for f in found:
            r, v, _ = orbit.propagate(f.state[:3], f.state[3:], now - f.t); starts.append(np.r_[r[0], v[0]])
        passes = [[Pass(_finder.x[j]) for j in f.members] for f in found]; X, P, chi = refit(starts, now, passes)
        out = [(sorted(f.members), s, c) for f, s, c, q, p in zip(found, X, P, chi, passes) if np.isfinite(q) and q < bound(2*sum(len(y.x.t) for y in p) - 6)]
    return out, time.perf_counter() - clock


class Live(Catalogue):
    """The rolling catalogue, fed one pass at a time. `who` (truth) is only read by label(), for the score and the count of wrong updates."""

    def __init__(self, truth, pool_hours):
        super().__init__([], np.empty(0, int), truth, SimpleNamespace(pool=pool_hours, workers=1)); self.updates, self.number, self.joins = [], [], []

    def add(self, i):
        """The one place where a sighting is joined to an orbit that exists, whichever path asked: a new pass, or a waiting one after a new
        orbit was accepted. Each join is written to `joins`; 'updates' and 'wrong' everywhere are counted from that list."""
        sizes = [len(m) for m in self.members]; before = radius95(self.P[:, :3, :3]) if len(self.X) else []; taken = super().add(i)
        for k, m in enumerate(self.members):
            if len(m) > sizes[k]:
                self.joins.append(dict(passed=i, orbit=k, wrong=bool(self.who[i] != self.label(k)), before=float(before[k]), after=float(radius95(self.P[k:k + 1, :3, :3])[0]), size=len(m)))   # wrong: score only
        return taken

    def counts(self):
        """What the page's header and end screen show as updates and wrong joins (live part; prepare.py empties the list)."""
        return dict(updates=len(self.joins), wrong=sum(j['wrong'] for j in self.joins))

    def new_pass(self, x, candidates, who):
        i = len(self.passes); self.passes.append(Pass(x)); self.who = np.append(self.who, who); self.candidates[i] = candidates; before = [len(m) for m in self.members]; old = self.log['ambiguous']
        if self.add(i):
            k = next((k for k, m in enumerate(self.members) if len(m) > before[k]), None)
            return i, 'ambiguous' if self.log['ambiguous'] > old else 'update', k
        self.pool.append(i); return i, 'new', None

    def waiting(self, now):
        self.pool = [i for i in self.pool if self.passes[i].t > now - self.a.pool*3600]; return list(self.pool)

    def accept(self, found, searched, now):
        """Orbits that came back from find_new(), computed for time `searched`. Returns their rows."""
        self.to(max(self.t, now)); rows = []
        for members, s, c in found:
            if not set(members) <= set(self.pool):
                continue                                                      # used by another orbit in the meantime
            X, P = rolling.move(s[None], c[None], self.t - searched); self.X, self.P = np.concatenate([self.X, X]), np.concatenate([self.P, P]); self.members.append(members); self.born.append(now); self.B.append(None)
            self.pool = [i for i in self.pool if i not in members]; rows.append(len(self.X) - 1)
        if rows:                                                              # the new orbits may explain more of the waiting passes
            old, self.pool = self.pool, []
            for i in old:
                if not self.add(i):
                    self.pool.append(i)
            self.to(now)
        return rows


class Engine:
    """run() is the clock. publish(event) gets everything the page shows; every event is made of what was just computed."""

    def __init__(self, world, publish, speed=1., view=640, pool_hours=24., wait=True, limit_s=None, threads=0, show=2, prepared=None, state=None, sync=False, board=OnComputer, machine=None):
        self.machine = machine; self.w, self.publish, self.speed, self.wait, self.limit, self.view, self.show, self.sync = world, publish, speed, wait, limit_s, view, show, sync; self.paused = self.stop = False
        self.every, self.states, self.sight, n = world.every, world.states, world.sight, len(world.satellites)
        context = mp.get_context('spawn'); self.pool = ProcessPoolExecutor(1, mp_context=context, initializer=child); self.pool.submit(ready).result()
        self.scene = sensor_scene.SensorScene(world.scenario, world.path, dict(settings=world.settings, mesh_sphere_albedo={}), *world.stars, observer=0); q = self.scene.sensor
        self.f, self.size = q.f, (q.width, q.height); self.table8 = self.scene.preview(np.arange(65536, dtype=np.uint16)); self.geo = sensor_scene.IdealGeometry(world.scenario, rolling_world.MemoryTrajectory(world.states, 10.))
        optics = star_removal.Optics(q.f, q.f, q.width/2, q.height/2, q.sigma, q.gain, q.top); false = m1.false_alarms_per_sr(q.f)
        self.satellites = [Camera(world, k, board(optics, self.scene.stars, self.scene.star_e/q.gain, false)) for k in range(n)]
        self.threads = ThreadPoolExecutor(threads or min(n, max(1, (os.cpu_count() or 4) - 2)))
        N = world.N; truth = np.full((len(world.states[::6]), N + 1, 6), np.nan); truth[:, :N] = world.states[::6, :N]; self.C = Live(truth, pool_hours); self.search = None; self.searched_pool = None
        self.sent = 0; self.times = {k: [] for k in ('read', 'm1', 'encode', 'm2', 'm3', 'update', 'm4', 'tick')}; self.said, self.passes_said = [], []; self.images = 0; self.version = 0; self.reported = 0.; self.false_tracks = 0
        self.first, self.history, self.fed = world.t0, [], set(); self.born_live = 0; self.sky = dict(pictures=0, empty=0, lights=0, false_lights=0, false_on_empty=0); self.need = None; self.wall = 0.; self.busy = 0.; self.now = None

        self.state = Path(state) if state else None; self.saved_at = time.perf_counter(); source = self.state if state_exists(self.state) else prepared
        if source:                                                            # a catalogue that is being kept: go on from it
            d = load_state(source); made = d.get('satellites', d.get('pair'))
            if list(made) != list(world.satellites) or d.get('every', self.every) != self.every or not world.t0 <= d['until'] <= world.t1:
                raise SystemExit(f'the kept catalogue (satellites {list(made)}, {d.get("every")}, until {d["until"]} s) does not belong to these pictures')
            self.first = d['until']; self.history = d['history']; self.C = d['catalogue']; self.reported = self.first; self.C.a.pool = pool_hours; self.passes_said = d['passes_said']; self.false_tracks = d['false_tracks']; self.fed = set(d['fed']); self.born_live = d.get('born_live', 0); self.sky.update(d.get('sky', {})); self.need = d.get('need')

    def save(self, t):
        """The whole catalogue and the simulated time t: every picture up to t is in it, no later one. A pass still open at t is NOT in it;
        going on, the pictures of its stretch are read again from the start of the stretch, so it is counted once."""
        self.saved_at = time.perf_counter()
        if not self.state or t <= self.first:
            return
        until = round(float(t), 1)
        write_state(self.state, dict(until=until, satellites=list(self.w.satellites), every=self.every, catalogue=self.C, history=self.history + [[self.first, until, 'images']],
                                     passes_said=self.passes_said, false_tracks=int(self.false_tracks), fed=self.fed, born_live=self.born_live, sky=self.sky, need=[getattr(x.board, 'since', None) for x in self.satellites]))

    # ---- helpers
    def observer_at(self, c, t):
        return self.satellites[c].states.at(np.array([t]), np.array([0]))[0][0]

    def truth_at(self, t):
        p, _ = self.geo.reader.sample(np.full(self.w.N, t), np.arange(self.w.N)); return p

    def pixels(self, points, camera, t):
        """Pixel places of points in space seen by a camera with its known attitude; None outside."""
        r, off = self.geo.cams.pose(np.array([t]), np.array([camera])); c = self.observer_at(camera, t) + off[0]; d = (points - c) @ r[0]
        return self.project(d)

    def project(self, d):
        with np.errstate(divide='ignore', invalid='ignore'):
            u, v = self.f*d[:, 0]/d[:, 2] + self.size[0]/2, self.f*d[:, 1]/d[:, 2] + self.size[1]/2
        ok = (d[:, 2] > 0) & (u >= 0) & (u < self.size[0]) & (v >= 0) & (v < self.size[1]); return [(float(a), float(b)) if k else None for a, b, k in zip(u, v, ok)]

    def say(self, t, text, kind='info', step=None):
        self.said.append(dict(t=t, text=text, kind=kind, step=step))

    def label(self, k):
        return f'{self.C.number[k]:02d}'

    # ---- what the page draws
    def table(self, t):
        """Catalogue at time t. `error` is the score: it needs the truth and is not used by the method."""
        C = self.C; self.version += 1; rows = []
        if len(C.X):
            C.to(max(C.t, t)); s = radius95(C.P[:, :3, :3]); truth = self.truth_at(C.t); times = np.linspace(0, 1, 73)
            for k in range(len(C.X)):
                w = C.label(k); e = float(np.linalg.norm(C.X[k, :3] - truth[w])) if w < self.w.N else None; r, v = C.X[k, :3], C.X[k, 3:]; a = 1/(2/np.linalg.norm(r) - v @ v/orbit.MU)
                period = 2*math.pi*math.sqrt(a**3/orbit.MU) if a > 0 else 6000.; ring = two_body(np.repeat(r[None], 73, 0), np.repeat(v[None], 73, 0), times*period)[0]
                per = [sum(self.C.passes[i].x.observer == c for i in C.members[k]) for c in range(len(self.satellites))]
                C.updates[k].append((C.t, float(s[k]), e, len(C.members[k]))); chain = sorted([round(C.passes[i].t), int(C.passes[i].x.observer), int(i < getattr(C, 'prepared', 0))] for i in C.members[k])[-60:]; rows.append(dict(chain=chain, prepared=all(x[2] for x in chain), id=self.label(k), passes=len(C.members[k]), per=per, sure=len(C.members[k]) >= rolling.CONFIRMED, r95=float(s[k]), error=e, born=C.born[k],
                    history=[[round(x[0]), round(x[1], 1), None if x[2] is None else round(x[2], 1), x[3]] for x in C.updates[k][-60:]], ring=np.round(ring/1e3).astype(int).tolist(), at=np.round(r/1e3).astype(int).tolist()))
        err = [r['error'] for r in rows if r['error'] is not None]; med = lambda v: float(np.median(v)) if v else None
        acc = dict(t=C.t, n=len(rows), good=sum(e <= 100 for e in err), r95=med([r['r95'] for r in rows]), error=med(err))
        return dict(**self.totals(), acc=acc, version=self.version, orbits=rows, waiting=[dict(t=self.C.passes[i].t, camera=int(self.C.passes[i].x.observer), prepared=int(i < getattr(self.C, 'prepared', 0))) for i in self.C.pool], log=dict(self.C.log, **self.C.counts()), passes=len(self.C.passes))

    def totals(self):
        """live_*: what happened from pictures (kept over a stop). prepared_*: what was made beforehand from ideal measurements."""
        C = self.C; log = getattr(C, 'prepared_log', None)
        n = C.counts()
        return dict(live_updates=n['updates'], live_wrong=n['wrong'], live_new=self.born_live, prepared_passes=getattr(C, 'prepared', 0), sky=dict(self.sky, false_tracks=int(self.false_tracks)),
                    prepared_orbits=getattr(C, 'prepared_orbits', 0), prepared_updates=None if log is None else int(log['updates']), prepared_wrong=None if log is None else int(log['wrong']))

    def summary(self):
        return {k: [round(float(np.median(v)), 2), round(float(np.percentile(v, 95)), 2), len(v)] for k, v in self.times.items() if v}

    # ---- M4 in the background
    def start_search(self, t):
        key = self.C.waiting(t)
        if self.search or len(key) < 3 or key == self.searched_pool:
            return
        self.searched_pool = key; self.search = (self.pool.submit(find_new, self.sent, [p.x for p in self.C.passes[self.sent:]], key, t), t, len(key)); self.sent = len(self.C.passes)

    def end_search(self, t, wait=0.):
        """Take the result if it is there (or arrives within `wait` seconds)."""
        if not self.search:
            return False
        job, searched, n = self.search
        try:
            found, seconds = job.result(wait) if wait else job.result(0)
        except TimeoutError:
            return False
        self.search = None; self.times['m4'].append(1e3*seconds); joined = len(self.C.joins); rows = self.C.accept(found, searched, t)
        self.born_live += len(rows)
        for k in rows:
            self.C.number.append(len(self.C.number) + 1); self.C.updates.append([])
            n_k = len(self.C.members[k]); r = float(radius95(self.C.P[k:k + 1, :3, :3])[0]); step = dict(result='born', id=self.label(k), passes=n_k, after=r, search=seconds)
            self.say(t, f'新物體 {self.label(k)}：{n_k} 次通過連成一條軌道（找了 {seconds:.1f} 秒）', 'born', step)
        for j in self.C.joins[joined:]:                                      # waiting passes that the new orbits explain: updates like any other
            x = self.C.passes[j['passed']].x; k = j['orbit']
            self.say(t, f'衛星{name(int(x.observer))} 之前放著的一次通過，是 {self.label(k)}，更新軌道', 'update', dict(result='update', late=True, camera=int(x.observer), seconds=round(x.t_end - x.t_start), waiting=len(self.C.pool),
                     id=self.label(k), passes=j['size'], before=j['before'], after=j['after'], wrong=j['wrong']))
        return bool(rows)

    # ---- the clock
    def timeline(self):
        """Every time with a prepared picture, and which satellites have one then."""
        out = {}
        for c, sat in enumerate(self.satellites):
            for f in sat.pictures.main:
                out.setdefault(f, []).append(c)
        return out

    def catch_up(self, rate):
        """Going on from a kept catalogue: the pictures of stretches that were open then are read again, so tracks and M1's memory are back."""
        for c, sat in enumerate(self.satellites):
            done = round(self.first*FPS)
            for stretch, (a, b) in sat.pictures.stretches.items():
                if a <= done < b:
                    need = self.need and self.need[c]; start = a if need is None else max(a, int(need*FPS))
                    for f in sorted(f for f, (_, _, s) in sat.pictures.main.items() if s == stretch and start <= f <= done):
                        sat.step(f, rate, self.table8, 0, False)               # passes that end here ended before the stop: they are in the catalogue

    def run(self):
        w = self.w; n = len(self.satellites); start = time.perf_counter(); rate = FPS/self.every
        times = self.timeline(); end_s = w.t1 if self.limit is None else min(w.t1, self.limit); done = round(self.first*FPS); frames = [f for f in sorted(times) if done < f < end_s*FPS or (not self.history and f == done)]
        self.publish(dict(type='start', pair=list(w.satellites), satellites_n=n, every=self.every, span=[w.t0, w.t1], prepared=dict(until=max([b for a, b, how in self.history if how == 'ideal'], default=0), passes=getattr(self.C, 'prepared', 0), orbits=getattr(self.C, 'prepared_orbits', len(self.C.X)), how='ideal measurements, not pictures') if self.history else None,
                          kept=dict(since=w.t0, live_from=self.first, history=self.history), size=self.size, fps=FPS, epoch=w.scenario['epoch_utc'], made_s=None, objects=w.N, runs_on=[x.board.place for x in self.satellites], devices=[getattr(x.board, 'device', None) for x in self.satellites],
                          computed=dict(machine=self.machine, cores=os.cpu_count(), pictures='simulated, prepared beforehand', complete=w.meta.get('complete', False), phones=sum(x.board.place != OnComputer.place for x in self.satellites))))
        previous = float(self.first); skips = 0
        if self.history:
            self.catch_up(rate); self.publish(dict(type='catalogue', t=previous, table=self.table(previous), said=self.take_said()))
        anchor, f0, speed, table, done_all = time.perf_counter(), None, self.speed, None, True
        for k, frame in enumerate(frames):
            while self.paused and not self.stop:
                time.sleep(.05); f0 = None
            if self.stop:
                done_all = False; break
            t = frame/FPS
            if t - previous > MERGE_S:                                         # nobody has a picture: the clock jumps
                skipped = t - previous; skips += 1; waited = time.perf_counter()  # a real system has this time to finish the search
                while not self.stop:
                    fresh = self.end_search(previous); self.start_search(previous)
                    if fresh:
                        self.publish(dict(type='catalogue', t=previous, table=self.table(previous), said=self.take_said()))
                    if not self.wait or not self.search or time.perf_counter() - waited > skipped/(self.speed or 1.):
                        break
                    self.publish(dict(type='wait', t=previous, waited=time.perf_counter() - waited, room=skipped/(self.speed or 1.), pool=self.search[2])); time.sleep(.25)
                self.publish(dict(type='skip', t0=previous, t1=t, skipped=skipped, part=skips, said=self.take_said())); f0 = None
            if f0 is None or speed != self.speed:
                speed = self.speed; anchor, f0 = time.perf_counter(), frame
            tick = time.perf_counter(); here = times[frame]
            shot = dict(zip(here, self.threads.map(lambda c: self.satellites[c].step(frame, rate, self.table8, self.view, c < self.show), here)))
            self.busy += time.perf_counter() - tick; self.images += len(here); changed = self.end_search(t); C = self.C
            for c, x in shot.items():
                for key in ('read', 'm1', 'encode', 'm2'):
                    self.times[key].append(x['ms'][key])
                for y, candidates, ms in x['done']:
                    changed |= self.finish(y, candidates, ms, c, self.satellites[c], x['stretch'], t)
            previous = t; self.now = t
            for x in shot.values():
                for key, v in x['sky'].items():
                    self.sky[key] += v
            if changed:
                self.start_search(t)
            if self.sync and self.search:
                changed |= self.end_search(t, 600.)
            if changed or t - self.reported >= 120:
                self.reported = t; table = self.table(t)
            views = []
            ahead = rolling.move(C.X, C.P, t - C.t)[0][:, :3] if len(C.X) else []
            for c in range(n):
                x = shot.get(c)
                if x is None:
                    views.append(dict(image=None, spots=[], stars=0, tracks=[], ms={}, expected=[])); continue
                expected = [[self.label(i), *np.round(p, 1).tolist()] for i, p in enumerate(self.pixels(ahead, c, t)) if p and self.clear(ahead[i], c, t)] if len(ahead) else []
                views.append(dict(image=x['image'] and base64.b64encode(x['image']).decode(), spots=np.round(x['uv'], 1).tolist(), stars=x['stars'], tracks=self.drawn(x['tracks'], c, t), ms={key: round(v, 1) for key, v in x['ms'].items()}, expected=expected))
            self.times['tick'].append(1e3*(time.perf_counter() - tick)); target = anchor + (frame - f0)/FPS/speed if speed else None; now = time.perf_counter()
            behind = max(0., now - target) if speed else None; wall = now - anchor; ran = (frame - f0)/FPS
            self.publish(dict(type='tick', t=t, wallclock=time.time(), speed=speed, every=self.every, behind=behind, factor=ran/wall if wall > 1 else None, cameras=views, satellites=[np.round(self.observer_at(c, t)/1e3).astype(int).tolist() for c in range(n)],
                              axis=[np.round(self.geo.cams.pose(np.array([t]), np.array([c]))[0][0][:, 2], 3).tolist() for c in range(n)], places=self.places(t), table=table, times=self.summary() if k % 5 == 0 else None, searching=self.search[2] if self.search else 0, said=self.take_said()))
            table = None
            if time.perf_counter() - self.saved_at > SAVE_S:
                self.save(t)
            if target and now < target:
                time.sleep(target - now)
        if done_all:
            previous = float(end_s if end_s >= w.t1 else previous)
        while self.search:                                                    # the search on its way
            if self.end_search(previous, 1.) and done_all:
                self.start_search(previous)
        if done_all:                                                          # the pictures are over: one last search over what is still waiting
            self.start_search(previous)
            while self.search:
                self.end_search(previous, 1.)
        self.wall = time.perf_counter() - start; self.save(previous); self.publish(dict(type='end', **self.totals(), t=previous, table=self.table(previous), times=self.summary(), seconds=self.wall, said=self.take_said(), stopped=self.stop, pictures_ended=done_all and end_s >= w.t1))
        self.threads.shutdown(); self.pool.shutdown(cancel_futures=True)

    def take_said(self):
        out, self.said = self.said, []; return out

    def drawn(self, tracks, c, t):
        out = []; q = self.scene.sensor
        for y in tracks:
            if t - y.t_end < 2.5:                                          # directions among the stars, drawn in the picture of now
                r = self.geo.cams.pose(np.array([t]), np.array([c]))[0][0]; u, v, z = m1.project(y.u, r, q.f, q.f, q.width/2, q.height/2)
                out.append(dict(n=y.n_detections, seconds=round(y.t_end - y.t_start, 1), line=[[round(float(a), 1), round(float(b), 1)] for a, b, d in zip(u, v, z) if d > 0 and 0 <= a < q.width and 0 <= b < q.height]))
        return out

    def clear(self, point, camera, t):
        return not sensor_scene.blocked(self.observer_at(camera, t), point[None])[0]

    def places(self, t):
        C = self.C
        return [] if not len(C.X) else np.round(rolling.move(C.X, C.P, t - C.t)[0][:, :3]/1e3).astype(int).tolist()

    def finish(self, y, candidates, m3_ms, camera, sat, stretch, t):
        """A pass is over: M3, comparison with the catalogue, update. `truth` only names the pass for the score."""
        key = (camera, stretch, round(float(y.t_start), 3), round(float(y.t_end), 3), int(y.n_detections))
        if key in self.fed:                                                   # read again after a stop: already in the catalogue
            return False
        self.fed.add(key); y.__dict__.update(observer=camera, satellite=camera); b = time.perf_counter()
        C = self.C; who = self.who(y, camera, sat.truth); self.false_tracks += who == self.w.N; old = radius95(rolling.move(C.X, C.P, t - C.t)[1][:, :3, :3]) if len(C.X) else []
        i, what, k = C.new_pass(y, candidates, who); C.to(max(t, C.t)); c = time.perf_counter()
        step = dict(result=what, camera=camera, seconds=round(y.t_end - y.t_start), waiting=len(C.pool))
        if what == 'update':
            step.update(id=self.label(k), passes=len(C.members[k]), before=float(old[k]), after=float(radius95(C.P[k:k + 1, :3, :3])[0]), wrong=bool(who != C.label(k)))   # wrong: for the score only, needs truth
        self.times['m3'].append(m3_ms); self.times['update'].append(1e3*(c - b)); self.passes_said.append(dict(t=y.t_start, end=y.t_end, camera=camera, n=y.n_detections, who=who, what=what, **(dict(orbit=step['id'], object_of_orbit=C.label(k), wrong=step['wrong']) if what == 'update' else {}))); eye = name(camera)
        self.say(t, f'衛星{eye}：{y.t_end - y.t_start:.0f} 秒的通過，' + (f'是 {self.label(k)}，更新軌道' if what == 'update' else '符合兩條軌道，不使用' if what == 'ambiguous' else '星表裡沒有，先放著'), what, step); return True

    def who(self, y, camera, truth):
        """For the score only: the true object near most samples of the track. M2 thins long tracks and its sample times then fall between
        pictures, so the true pixel place of every object is interpolated to the sample time."""
        z = np.array([(a, b, u, v) for a, b, u, v, _ in truth]).reshape(-1, 4)
        if not len(z):
            return self.w.N
        pix = [self.project((u @ self.geo.cams.pose(np.array([t]), np.array([camera]))[0][0])[None])[0] for t, u in zip(y.t, y.u)]
        best = np.full(len(y.t), np.inf); near = np.full(len(y.t), self.w.N)
        for n in np.unique(z[:, 1]):
            own = z[z[:, 1] == n]; own = own[np.argsort(own[:, 0])]
            for k, (t, p) in enumerate(zip(y.t, pix)):
                if p and np.abs(own[:, 0] - t).min() <= 1.01*self.every/FPS:
                    d = math.hypot(np.interp(t, own[:, 0], own[:, 2]) - p[0], np.interp(t, own[:, 0], own[:, 3]) - p[1])
                    if d < best[k]:
                        best[k], near[k] = d, int(n)
        return majority(near[best < 5], len(y.t), self.w.N)

    def score(self):
        """Truth is used here, after everything is decided. What was possible counts only the time the catalogue had data from: from the start
        of the pictures for a start from nothing, from 0 h for one made beforehand."""
        who = np.array([p['who'] for p in self.passes_said], int); w = self.w; since = min((a for a, _, _ in self.history), default=self.first)
        both = self.sight[(self.sight[:, 0] >= since) & (self.sight[:, 0] <= self.C.t)]; per = {}
        for n in np.unique(both[:, 2]):
            spans = []
            for c in range(len(self.satellites)):
                t = np.sort(both[(both[:, 2] == n) & (both[:, 1] == c), 0]); cut = np.flatnonzero(np.r_[True, data.new_pass(np.diff(t)), True]) if len(t) else []; spans += [(c, float(t[a]), float(t[b - 1])) for a, b in zip(cut, cut[1:]) if b - a >= 4]
            per[int(n)] = data.count_spans(spans)
        C = self.C; label = [C.label(k) for k in range(len(C.X))]; s = radius95(C.P[:, :3, :3]) if len(C.X) else []; truth = self.truth_at(C.t); e = [float(np.linalg.norm(C.X[k, :3] - truth[i])) if i < w.N else None for k, i in enumerate(label)]
        found = {i: dict(orbit=self.label(k), passes=len(C.members[k]), error_m=e[k], r95_m=float(s[k]), born_h=C.born[k]/3600, mixed=len(set(C.who[C.members[k]].tolist())) > 1) for k, i in enumerate(label)}
        return dict(objects=[dict(object=n, passes_possible=per[n], passes_found=int((who == n).sum()), **found.get(n, {})) for n in sorted(per, key=lambda n: -per[n])], seen=len(per), three_possible=sum(v >= 3 for v in per.values()), three_found=int((np.bincount(who, minlength=w.N + 1)[:w.N] >= 3).sum()),
                    orbits=len(C.X), within_100m=sum(x is not None and x <= 100 for x in e), false_tracks=int(self.false_tracks), log=dict(C.log, **C.counts()), images=self.images, sky=dict(self.sky), complete=self.w.meta.get('complete', False), pictures_per_s=round(self.images/self.busy, 1) if self.busy else None, satellites=list(self.w.satellites), times_ms_median_p95_n=self.summary())
