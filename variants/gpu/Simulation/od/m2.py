"""M2: link the detections of each camera from frame to frame into tracklets, assuming a constant rate.

Two ways to link. The plain one takes any pair of detections as a start and counts gaps in frames: right when every detection
is a target and none is missing, as in the ideal layer. The other one is for detections of M1 and for any camera. It knows no
frame count, field or pixel: only times, the uncertainty of each detection, how fast a rate can change, and the density of
false alarms. Every link gets a risk: the expected number of false alarms that would have been as close to the prediction or
closer, over the images it waited."""
import math

import numpy as np

from od import orbit
from od.data import Tracklet, pass_gap_frames
from od.parallel import pool_map

MAX_GAP = 10                    # frames a target may be missing (plain linking)
MAX_SAMPLES = 40                # samples kept per tracklet
WINDOW = 15                     # last detections used for the prediction
GATE_MAX = math.radians(10.0)
GATE_AFTER_GAP = math.radians(2.0)      # for a single detection that was missing in the next frame

# With false alarms. An object at range r that passes with relative speed v turns at w <= v/r; its rate changes by at most 2 w v/r
# per second and that change by at most 6 w (v/r)^2 per second (straight relative motion). Once the change of the rate is measured,
# so is v/r: (v/r)^2 = w^2 + (change / 2 w)^2.
TURN = 16e3 / 100e3             # 1/s: two low orbits meeting head on at 100 km, the closest pass considered
SIGMAS = 6.0
MEASURED_MARGIN = 2.0           # v/r grows while the object approaches; doubled, it covers a halved range within the prediction
START_IMAGES = 3                # images between neighbours of a start: a target seen in 30 % of the images gives one within a few tries
WAIT_RISK = 0.01                # expected false alarms in the search areas of one track while it waits data.PASS_GAP_S for its target
END_RISK = 1e-3                 # a last detection with more risk than this, and nothing after it, is dropped
EVIDENCE = 1e-7                 # expected false tracklets per false alarm; a full run (50 cameras, 2 h, 10 Hz) has 7e5 false alarms
MIN_DETECTIONS = 4              # three fix a position, a rate and its change; the fourth confirms them
FIT_COUNTS = (2, 3, 4, 6, 9, 14, 21, 32, 48)


class _Track:
    """A growing tracklet as Python floats: faster than numpy for these short windows."""

    def __init__(self, frame, t, u, sigma, row):
        self.frames, self.t, self.u, self.sigma, self.rows = [frame], [t], [u], [sigma], [row]

    def add(self, frame, t, u, sigma, row):
        for values, x in zip((self.frames, self.t, self.u, self.sigma, self.rows), (frame, t, u, sigma, row)):
            values.append(x)

    def believable(self):
        """Drop a doubtful last detection and those of the first three that do not fit what came after them, seen backwards.
        Then say whether false alarms alone could hardly have made this track."""
        if self.risks[-1] > END_RISK:
            for values in (self.frames, self.t, self.u, self.sigma, self.rows, self.risks):
                values.pop()
        for i in (2, 1, 0):         # the start was judged before the path was known
            after = slice(i + 1, i + 1 + FIT_COUNTS[-1])
            if len(self.t) - i - 1 < MIN_DETECTIONS:
                continue
            p, bend, noise = _fit([-t for t in self.t[after]][::-1], self.u[after][::-1], self.sigma[after][::-1], -self.t[i])
            if math.dist(p, self.u[i]) > bend + SIGMAS * math.sqrt(noise + self.sigma[i]**2):
                for values in (self.frames, self.t, self.u, self.sigma, self.rows):
                    del values[i]
                del self.risks[max(i - 1, 0)]
        return len(self.t) >= MIN_DETECTIONS and _chance(self.risks) <= EVIDENCE

    def predict(self, frame, t):
        """Expected direction at time t and the largest accepted angle from it."""
        missing = frame - self.frames[-1]
        if len(self.t) == 1:
            return self.u[0], GATE_MAX if missing == 1 else GATE_AFTER_GAP
        times, us, sigma = self.t[-WINDOW:], self.u[-WINDOW:], max(self.sigma[-WINDOW:])
        inv_n = 1.0 / len(times)
        t_sum = 0.0
        for x in times:
            t_sum += x
        t_mean = t_sum * inv_n
        s_tt, mean, slope = 0.0, [0.0] * 3, [0.0] * 3
        for x, u in zip(times, us):
            dt = x - t_mean
            s_tt += dt * dt
            for k in range(3):
                mean[k] += u[k]
                slope[k] += dt * u[k]
        inv_tt, ahead = 1.0 / s_tt, t - t_mean
        p = [mean[k] * inv_n + slope[k] * inv_tt * ahead for k in range(3)]
        inv_len = 1.0 / math.sqrt(p[0] * p[0] + p[1] * p[1] + p[2] * p[2])
        spread = sigma * math.sqrt(inv_n + ahead * ahead * inv_tt)
        return [x * inv_len for x in p], min(math.radians(1.0 * missing + 0.8) + 6.0 * spread, GATE_MAX)


def _link_camera(frames, detections):
    """frames: sorted, one per detection; detections: (t, u, sigma, row). Returns tracks of at least two detections."""
    done, active = [], []
    starts = np.flatnonzero(np.r_[True, frames[1:] != frames[:-1], True]).tolist()
    for a, b in zip(starts, starts[1:]):
        frame, now = int(frames[a]), detections[a:b]
        done += [x for x in active if frame - x.frames[-1] > MAX_GAP]
        active = [x for x in active if frame - x.frames[-1] <= MAX_GAP]
        pairs = []
        for i, track in enumerate(active):
            p, gate = track.predict(frame, now[0][0])
            limit = 2.0 * math.sin(0.5 * gate)
            for j, (_, u, _, _) in enumerate(now):
                dx, dy, dz = p[0] - u[0], p[1] - u[1], p[2] - u[2]
                d2 = dx * dx + dy * dy + dz * dz
                if d2 <= limit * limit:
                    pairs.append((d2, i, j))
        used_tracks, used = set(), set()
        for _, i, j in sorted(pairs):           # closest pairs first
            if i not in used_tracks and j not in used:
                used_tracks.add(i)
                used.add(j)
                active[i].add(frame, *now[j])
        active += [_Track(frame, *d) for j, d in enumerate(now) if j not in used]
    return [x for x in done + active if len(x.t) >= 2]


def _fit(t, u, sigma, at):
    """Prediction at time `at`, the largest error of its curve, and the variance of its noise.

    A line or a parabola through the last k points, whichever k and curve leave the smallest search angle: many points average
    the noise, few points keep the error of the curve small. So the span of the fit follows from the noise, not the image rate."""
    n = min(len(t), FIT_COUNTS[-1])
    counts = np.array([k for k in FIT_COUNTS if k <= n])
    t, u, sigma = np.array(t[-n:][::-1]), np.array(u[-n:][::-1]), np.array(sigma[-n:][::-1])        # newest first
    unit = t[0] - t[-1]
    x, h = (t - t[0]) / unit, (at - t[0]) / unit
    sums = np.cumsum(x[:, None] ** np.arange(6), axis=0)[counts - 1]
    worst = np.maximum.accumulate(sigma)[counts - 1]
    rate = np.minimum(np.linalg.norm(u[0] - u[counts - 1], axis=1) / (t[0] - t[counts - 1]), TURN)
    best = None
    for order, first in ((1, 0), (2, 2)):       # a parabola needs four points to have any check
        if len(counts) <= first:
            break
        m = order + 1
        size = np.add.outer(np.arange(m), np.arange(m))
        c = np.linalg.solve(sums[first:][:, size], np.broadcast_to(h ** np.arange(m), (len(counts) - first, m))[..., None])[..., 0]    # weight of a point: c0 + c1 x + ...
        next_term = np.abs((c * sums[first:, m:2 * m]).sum(1) - h**m) * unit**m / math.factorial(m)
        if order == 1:
            bend = next_term * 2.0 * rate[first:] * TURN
        else:
            w = rate[first:]
            a = np.linalg.solve(sums[first:][:, size], np.broadcast_to([0.0, 0.0, 2.0], (len(w), 3))[..., None])[..., 0]    # weights of the second derivative
            curve = np.array([((x[:k, None] ** np.arange(3)) @ q) @ u[:k] for k, q in zip(counts[first:], a)])
            curve -= (curve @ u[0])[:, None] * u[0]
            change = (np.linalg.norm(curve, axis=1) + SIGMAS * np.sqrt(np.maximum(a[:, 2] * 2.0, 0.0)) * worst[first:]) / unit**2
            closing = w**2 + (change / (2.0 * np.maximum(w, 1e-12)))**2
            bend = next_term * 6.0 * w * np.minimum(MEASURED_MARGIN * closing, TURN**2)
        noise = np.maximum(c @ h ** np.arange(m), 0.0) * worst[first:]**2
        gate = bend + SIGMAS * np.sqrt(noise + worst[first:]**2)
        i = int(np.argmin(gate))
        if best is None or gate[i] < best[0]:
            best = float(gate[i]), float(bend[i]), float(noise[i]), counts[first + i], c[i]
    _, bend, noise, k, c = best
    p = (x[:k, None] ** np.arange(len(c)) @ c) @ u[:k]
    return (p / np.linalg.norm(p)).tolist(), bend, noise


def _chance(risks):
    """Chance that false alarms alone give a product of risks this small (Fisher's method for combining tests)."""
    log = -sum(math.log(max(x, 1e-300)) for x in risks)
    if log <= 0.0:
        return 1.0
    return min(1.0, sum(math.exp(i * math.log(log) - log - math.lgamma(i + 1)) for i in range(len(risks))))


def _start(a, b, c):
    """How well three detections (frame, t, u, sigma, row) fit one passing object, 0 is a constant rate and above 1 is impossible;
    and by how much the third differs from the line through the others."""
    g, h = b[1] - a[1], c[1] - b[1]
    noise = max(a[3], b[3], c[3])
    rate = max(math.dist(a[2], b[2]) / g, math.dist(b[2], c[2]) / h)
    if rate > TURN + SIGMAS * noise * math.sqrt(2.0) / min(g, h):
        return math.inf, 0.0
    # distance of the middle one from the line between the others
    off = math.dist(b[2], [(h * x + g * z) / (g + h) for x, z in zip(a[2], c[2])])
    chord = math.dist(a[2], c[2])**2 / 8        # a straight chord runs below the arc of a great circle
    allowed = min(rate, TURN) * TURN * g * h + SIGMAS * noise * math.sqrt(1.0 + (g * g + h * h) / (g + h)**2) + chord
    return off / allowed, off * (g + h) / g


def _link_clutter(frames, detections, fps, false_per_sr):
    """As _link_camera, for detections that include false alarms, false_per_sr of them per image and steradian."""
    done, active, loose = [], [], []            # loose: detections in no track, still usable for a start
    cuts = np.flatnonzero(np.r_[True, frames[1:] != frames[:-1], True]).tolist()
    longest = max(1, pass_gap_frames(fps))   # images

    def risk(angle, images, sigma=0.0):         # three sigma: how close is not known better than that
        return images * false_per_sr * math.pi * (angle + 3.0 * sigma)**2

    widest = math.sqrt(WAIT_RISK / risk(1.0, longest)) if false_per_sr > 0 else math.inf
    for a, b in zip(cuts, cuts[1:]):
        frame = int(frames[a])
        done += [x for x in active if frame - x.frames[-1] > longest]
        active = [x for x in active if frame - x.frames[-1] <= longest]
        loose = [x for x in loose if frame - x[0] <= 2 * START_IMAGES]
        now = [(frame, *d) for d in detections[a:b]]
        pairs = []
        for i, track in enumerate(active):
            p, bend, noise = _fit(track.t, track.u, track.sigma, now[0][1])
            for j, x in enumerate(now):
                gate = min(bend + SIGMAS * math.sqrt(noise + x[3]**2), widest)
                if (d := math.dist(p, x[2])) <= gate:
                    pairs.append((d, i, j, math.sqrt(noise + x[3]**2)))
        used_tracks, used = set(), set()
        for d, i, j, sigma in sorted(pairs):     # closest pairs first
            if i not in used_tracks and j not in used:
                used_tracks.add(i)
                used.add(j)
                active[i].risks.append(risk(d, frame - active[i].frames[-1], sigma))
                active[i].add(*now[j])
        now = [x for j, x in enumerate(now) if j not in used]

        starts = []
        for j, c in enumerate(now):
            for k, y in enumerate(loose):
                if c[0] - y[0] > START_IMAGES:
                    continue
                for i, x in enumerate(loose):
                    if 0 < y[0] - x[0] <= START_IMAGES:
                        score, angle = _start(x, y, c)
                        if score <= 1.0:
                            starts.append((score, i, k, j, angle))
        used, used_now = set(), set()
        for _, i, k, j, angle in sorted(starts):
            if i not in used and k not in used and j not in used_now:
                used |= {i, k}
                used_now.add(j)
                x, y, c = loose[i], loose[k], now[j]
                track = _Track(*x)
                track.add(*y)
                track.add(*c)
                noise = max(x[3], y[3], c[3])
                track.risks = [risk(math.dist(x[2], y[2]), y[0] - x[0], 1.5 * noise),
                               risk(angle, c[0] - y[0], noise * math.sqrt(1.0 + ((c[1] - x[1])**2 + (c[1] - y[1])**2) / (y[1] - x[1])**2))]
                active.append(track)
        loose = [x for i, x in enumerate(loose) if i not in used] + [x for j, x in enumerate(now) if j not in used_now]
    return [x for x in done + active if x.believable()]


def _thin(t, u, sigma, bent=False):
    """At most MAX_SAMPLES samples: a parabola (line for 2 or 3 points) per bin, evaluated at the bin's mean time.

    bent: give those lines the curvature of the points around them. At 30 Hz it does not matter; at 1 to 10 Hz a chord between
    neighbours misses a close pass by more than the error of M1."""
    if len(t) <= MAX_SAMPLES:
        return t, u, sigma
    out = []
    for i in np.array_split(np.arange(len(t)), MAX_SAMPLES):
        if len(i) == 1:
            out.append((t[i[0]], u[i[0]], sigma[i[0]]))
            continue
        t_mid = float(np.mean(t[i]))
        dt = t[i] - t_mid
        centre = np.mean(u[i], axis=0)
        centre /= np.linalg.norm(centre)
        e1, e2 = (e[0] for e in orbit.tangent_basis(centre[None]))
        xy = np.column_stack([u[i] @ e1, u[i] @ e2])
        if len(i) <= 3:
            c = np.linalg.lstsq(np.column_stack([np.ones(len(i)), dt]), xy, rcond=None)[0][0]
            variance = 1.0 / len(i)
            if bent:
                w = np.arange(max(0, i[0] - 2), min(len(t), i[-1] + 3))
                c = c - np.polyfit(t[w] - t_mid, np.column_stack([u[w] @ e1, u[w] @ e2]), 2)[0] * np.mean(dt * dt)
        else:
            x = dt / np.max(np.abs(dt))
            X = np.column_stack([np.ones(len(i)), x, x * x])
            inv = np.linalg.inv(X.T @ X)
            c = (inv @ (X.T @ xy))[0]
            variance = max(float(inv[0, 0]), 1.0 / len(i))
        fitted = centre + c[0] * e1 + c[1] * e2
        out.append((t_mid, fitted / np.linalg.norm(fitted), float(np.max(sigma[i])) * math.sqrt(variance)))
    return tuple(np.array(x) for x in zip(*out))


def _per_camera(value, count, name):
    """One number for all cameras, or one for each of them in the order of their numbers."""
    value = np.asarray(value, float)
    if value.shape not in ((), (count,)):
        raise ValueError(f'{name}: give one number, or one for each of the {count} cameras')
    return np.broadcast_to(value, count)


def _image_numbers(t, observer, rates):
    """In which image of its camera each detection is, counted from any one of them. Only the image rate is known, not when the
    images are taken. The times of one camera, in images, share a fraction, apart from their errors: cut the circle of fractions in
    the middle of its widest empty part, so that no error next to a border changes a number. Errors up to 0.4 of an
    image are harmless from about 40 detections on; closer to half an image, or with fewer detections, a number can be wrong."""
    x, frames = t * rates[observer], np.empty(len(t), np.int64)
    for camera in np.unique(observer):
        mine = observer == camera
        fraction = np.sort(x[mine] % 1.0)
        empty = np.diff(fraction, append=fraction[0] + 1.0)
        widest = int(np.argmax(empty))
        frames[mine] = np.floor(x[mine] - (fraction[widest] + empty[widest] / 2))
    return frames


def _one_camera(job):
    camera, frames, detections, fps, false_per_sr = job
    return [(camera, x) for x in (_link_camera(frames, detections) if false_per_sr is None else _link_clutter(frames, detections, fps, false_per_sr))]


def link(measurements, observers, fps, progress=None, false_per_sr=None, workers=1):
    """Tracklets in canonical order, and for each the rows of `measurements` it was made from.

    measurements: data.Measurements, any order; observers: data.ObserverStates; fps: images per second of the cameras;
    false_per_sr: for detections of M1, expected false alarms per image and steradian (m1.false_alarms_per_sr); 0 when there are none.
    Both are one number for all cameras or one for each. workers: processes; every camera is linked by itself, so their number never
    changes the result. The clocks of the cameras need not agree on when an image is taken."""
    z = measurements
    if not np.all(z.sigma > 0):
        raise ValueError('every measurement needs sigma > 0')
    count = observers.states.shape[1]
    if len(z.t) and not 0 <= z.observer.min() <= z.observer.max() < count:
        raise ValueError(f'a measurement of a camera outside the {count} observer states')
    rates = _per_camera(fps, count, 'images per second')
    if not (np.isfinite(rates) & (rates > 0)).all():
        raise ValueError('images per second must be > 0')
    densities = None if false_per_sr is None else _per_camera(false_per_sr, count, 'false alarms').tolist()
    frames = _image_numbers(z.t, z.observer, rates)
    order = np.lexsort((z.u[:, 2], z.u[:, 1], z.u[:, 0], frames, z.observer))
    cuts = np.flatnonzero(np.diff(z.observer[order], prepend=-1, append=-1)).tolist()
    jobs = []
    for a, b in zip(cuts, cuts[1:]):
        i = order[a:b]
        camera = int(z.observer[i[0]])
        jobs.append((camera, frames[i], list(zip(z.t[i].tolist(), z.u[i].tolist(), z.sigma[i].tolist(), i.tolist())), float(rates[camera]), None if densities is None else densities[camera]))
    with pool_map(min(workers, len(jobs))) as run:
        found = [x for camera in run(_one_camera, jobs, progress) for x in camera]
    found.sort(key=lambda x: (x[1].t[0], x[0], x[1].u[0]))

    tracklets = []
    for observer, x in found:
        t, u, sigma = _thin(np.array(x.t), np.array(x.u), np.array(x.sigma), false_per_sr is not None)
        pos, vel = observers.at(t, np.full(len(t), observer))
        satellite = observer if observers.satellite is None else int(observers.satellite[observer])
        error = np.full(len(t), 0.0 if observers.pos_sigma is None else observers.pos_sigma[observer])
        tracklets.append(Tracklet(observer, len(x.t), x.t[0], x.t[-1], t, u, sigma, pos, vel, satellite, error))
    return tracklets, [np.array(x.rows) for _, x in found]
