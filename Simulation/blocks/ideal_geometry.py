"""B1 geometry + B7 ideal measurement: noiseless per-frame angles for every
object whose centre projects inside a camera image.

Ideal on purpose (v1). Every simplification is listed in SIMPLIFICATIONS and
written to the manifest; realism blocks act later on the L1 output.

Screening is conservative: a coarse 1 s grid flags (camera, object, second)
when the line of sight could reach the image within that second, using the
bound  angle change <= asin(s / r),  s = |dv|*1 s + 0.5*a_max*(1 s)^2,
plus the camera's own rotation. Flagged seconds are evaluated at every frame.
"""
import json
import math
from pathlib import Path
import numpy as np
from blocks.earthshine import earth_albedo
from blocks.truth_columns import truth_columns

R_EARTH_M = 6378137.0
A_REL_MAX = 20.0  # m/s^2, bound on relative acceleration of two LEO objects

SIMPLIFICATIONS = [
    'ideal: no measurement noise, no detection probability, no false alarms',
    'target treated as a point at its centre of mass; partial objects at the image border ignored',
    'no flux; visibility = in image and sunlit and not behind Earth, and within camera.limiting_mag and camera.sun_exclusion_deg where the camera states them',
    'Earth = sphere R=6378137 m, no atmosphere height; cylindrical Earth shadow',
    'no light-time, aberration or refraction; UTC from epoch + frame/fps, no leap-second handling',
    'trajectory = existing GMAT point-mass run; no J2, drag, SRP, third body, manoeuvres',
    'observer navigation and attitude are truth; no GNSS, clock or pointing error',
]


def quat_matrix(q):
    q = np.asarray(q, dtype=float)
    x, y, z, w = (q[..., i] for i in range(4))
    return np.stack([
        np.stack([1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)], -1),
        np.stack([2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)], -1),
        np.stack([2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)], -1)], -2)


def axis_angle_matrix(axis, theta):
    axis = np.asarray(axis, dtype=float); theta = np.asarray(theta, dtype=float)
    kx, ky, kz = axis[..., 0], axis[..., 1], axis[..., 2]
    zero = np.zeros_like(kx)
    K = np.stack([np.stack([zero, -kz, ky], -1), np.stack([kz, zero, -kx], -1), np.stack([-ky, kx, zero], -1)], -2)
    s = np.sin(theta)[..., None, None]; c = np.cos(theta)[..., None, None]
    return np.eye(3) + s*K + (1-c)*(K @ K)


def camera_rates(scenario):
    """Images per second of every camera: the `fps` of the world, or that of each camera in a world of different cameras."""
    observers = scenario['observers']; own = [o.get('camera', {}).get('fps') for o in observers]
    if 'fps' in scenario:
        if any(x is not None for x in own):
            raise ValueError('images per second: either one fps for the world or one for every camera, not both')
        return np.full(len(observers), scenario['fps'])
    if None in own:
        raise ValueError(f'camera {own.index(None)} states no fps, and neither does the world')
    return np.asarray(own)


def one_rate(rates):
    """For programs that handle only one image rate."""
    if len(set(np.asarray(rates).tolist())) != 1:
        raise ValueError(f'this program needs one image rate for all cameras, the world has {sorted(set(np.asarray(rates).tolist()))}')
    return rates[0].item()


class Cameras:
    """Body-fixed cameras on constant-body-rate observers (same as monitor_population.spin). Each has its own size and field:
    widths, heights, focal (px) and half_diags. width, height, fx, fy and half_diag are for worlds of equal cameras only."""

    def __init__(self, observers):
        cams = [o['camera'] for o in observers]
        if any(c['pointing']['mode'] != 'body_fixed' for c in cams):
            raise ValueError('v1 supports body_fixed cameras only; no silent substitution')
        self.widths, self.heights = (np.asarray([c[k] for c in cams]) for k in ('width', 'height'))
        self.focal = np.asarray([c['width']/(2*math.tan(math.radians(c['horizontal_fov_deg'])/2)) for c in cams])
        self.half_diags = np.asarray([math.atan(math.hypot(w/(2*f), h/(2*f))) for w, h, f in zip(self.widths.tolist(), self.heights.tolist(), self.focal.tolist())])
        self.count = len(cams)
        self.R0 = quat_matrix([o['initial_state']['quaternion_body_to_world_xyzw'] for o in observers])
        w = np.asarray([o['initial_state']['angular_velocity_body_rad_s'] for o in observers], dtype=float)
        self.rate = np.linalg.norm(w, axis=1)
        self.axis = np.divide(w, self.rate[:, None], out=np.zeros_like(w), where=self.rate[:, None] > 0)
        self.Rcam = quat_matrix([c['body_from_camera']['quaternion_xyzw'] for c in cams])
        self.offset = np.asarray([c['body_from_camera']['translation_m'] for c in cams], dtype=float)
        self.limiting_mag = np.asarray([c.get('limiting_mag', math.inf) for c in cams], dtype=float)  # faintest target each camera can see
        self.sun_exclusion = np.radians([c.get('sun_exclusion_deg', 0.0) for c in cams])  # no observations while the Sun is this close to the axis
        self.limited = bool(np.isfinite(self.limiting_mag).any() or (self.sun_exclusion > 0).any())

    def _same(self, values):
        if len(set(values.tolist())) != 1:
            raise ValueError('this program needs one camera format for all observers, the world has several')
        return values[0].item()

    width = property(lambda self: self._same(self.widths))
    height = property(lambda self: self._same(self.heights))
    fx = fy = property(lambda self: self._same(self.focal))
    half_diag = property(lambda self: self._same(self.half_diags))

    def pose(self, t, m):
        """t, m broadcastable arrays -> R_world_from_camera (...,3,3), centre offset in world (...,3)."""
        Rb = self.R0[m] @ axis_angle_matrix(self.axis[m], self.rate[m]*t)
        return Rb @ self.Rcam[m], np.einsum('...ij,...j->...i', Rb, self.offset[m])


class IdealGeometry:
    name = 'B1+B7.ideal_geometry'
    version = '1'
    produces = 'bastion.l1.angles/1'

    def __init__(self, scenario, reader):
        self.s = scenario; self.reader = reader; self.rates = camera_rates(scenario)
        self.N = len(scenario['objects']); self.M = len(scenario['observers'])
        if reader.n != self.N + self.M + 2:
            raise ValueError('Trajectory entity count does not match scenario objects+observers+Sun+Moon')
        self.sun = self.N + self.M
        self.ids = np.asarray([o['instance_id'] for o in scenario['objects']], dtype=np.int32)
        self.cams = Cameras(scenario['observers']); self.earth_albedo = earth_albedo(scenario)
        # Per-entity acceleration bound (T08): read from the trajectory manifest so hyperbolic/comet targets are not
        # screened with a LEO assumption; fall back to A_REL_MAX/2 per entity only when no manifest exists.
        self.acc_bound = np.full(self.N + self.M, 0.5*A_REL_MAX); self.acc_bound_source = 'A_REL_MAX fallback'
        manifest = Path(getattr(reader, 'path', '')).with_name('manifest.json') if getattr(reader, 'path', None) else None
        if manifest is not None and manifest.is_file():
            bounds = json.loads(manifest.read_text(encoding='utf-8')).get('bounds')
            if bounds and len(bounds) >= self.N + self.M:
                self.acc_bound = np.asarray([float(b['max_acceleration_m_s2']) for b in bounds[:self.N + self.M]])
                self.acc_bound_source = 'trajectory_manifest'
        self.size_m = np.asarray([float(o['size_m']) if o.get('size_m') is not None else float('nan') for o in scenario['objects']], dtype=np.float64)
        self.albedo = np.asarray([float(o['albedo']) if o.get('albedo') is not None else float('nan') for o in scenario['objects']], dtype=np.float64)

    fps = property(lambda self: one_rate(self.rates))

    def screen(self, t0, seconds):
        """Return flagged (k, m, n) for intervals [t0+k, t0+k+1)."""
        tc = t0 + np.arange(seconds + 1, dtype=float)
        P, V = self.reader.sample(tc[:, None], np.arange(self.N + self.M)[None, :])
        Rwc, off = self.cams.pose(tc[:, None], np.arange(self.M)[None, :])
        centre = P[:, self.N:] + off
        dp = P[:, None, :self.N] - centre[:, :, None]
        dv = V[:, None, :self.N] - V[:, self.N:][:, :, None]
        z = np.einsum('kmj,kmnj->kmn', Rwc[..., :, 2], dp)
        r = np.linalg.norm(dp, axis=-1)
        ang = np.arccos(np.clip(z/r, -1, 1))
        s = np.linalg.norm(dv, axis=-1) + 0.5*(self.acc_bound[None, self.N:, None] + self.acc_bound[None, None, :self.N])
        delta = np.where(s < 0.5*r, np.arcsin(np.minimum(1, s/r)), math.pi) + self.cams.rate[None, :, None] + 1e-4
        flag = ang <= self.cams.half_diags[None, :, None] + delta
        return np.argwhere(flag[:-1] | flag[1:])

    def evaluate(self, t0, seconds, total_frames):
        """`frame` counts the images of the row's own camera from t = 0. total_frames: one number, or one for each camera."""
        kmn = self.screen(t0, seconds)
        if not len(kmn):
            return None
        per = self.rates[kmn[:, 1]]; row = np.repeat(np.arange(len(kmn)), per); j = np.arange(len(row)) - np.repeat(np.cumsum(per) - per, per)
        m, n = kmn[row, 1], kmn[row, 2]; frame = ((t0 + kmn[row, 0])*per[row] + j).astype(np.int64)
        keep = frame < np.broadcast_to(total_frames, self.M)[m]
        frame, m, n = frame[keep], m[keep], n[keep]
        t = frame/self.rates[m]
        po, vo = self.reader.sample(t, n)
        pc, vc = self.reader.sample(t, self.N + m)
        ps, _ = self.reader.sample(t, np.full_like(n, self.sun))
        Rwc, off = self.cams.pose(t, m)
        c = pc + off
        dp = po - c
        cv = np.einsum('rji,rj->ri', Rwc, dp)
        zc = cv[:, 2]
        with np.errstate(divide='ignore', invalid='ignore'):
            u = self.cams.focal[m]*cv[:, 0]/zc + self.cams.widths[m]/2
            v = self.cams.focal[m]*cv[:, 1]/zc + self.cams.heights[m]/2
        inside = (zc > 0) & (u >= 0) & (u < self.cams.widths[m]) & (v >= 0) & (v < self.cams.heights[m])
        if not inside.any():
            return None
        sel = np.flatnonzero(inside)
        frame, m, n, u, v, po, vo, c, vc, ps, dp = (a[sel] for a in (frame, m, n, u, v, po, vo, c, vc, ps, dp))
        r = np.linalg.norm(dp, axis=1); los = dp/r[:, None]
        dv = vo - vc
        shat = ps/np.linalg.norm(ps, axis=1)[:, None]
        along = np.einsum('ri,ri->r', po, shat)
        perp = np.linalg.norm(po - along[:, None]*shat, axis=1)
        sunlit = (along > 0) | (perp > R_EARTH_M)
        tau = np.clip(-np.einsum('ri,ri->r', c, dp)/np.einsum('ri,ri->r', dp, dp), 0, 1)
        occluded = np.linalg.norm(c + tau[:, None]*dp, axis=1) < R_EARTH_M
        to_sun = ps - po; to_obs = c - po
        phase = np.arccos(np.clip(np.einsum('ri,ri->r', to_sun, to_obs)/(np.linalg.norm(to_sun, axis=1)*np.linalg.norm(to_obs, axis=1)), -1, 1))
        truth = truth_columns(c, vc, po, vo, ps, self.size_m[n], self.albedo[n], self.earth_albedo)
        order = np.lexsort((self.ids[n], m, t[sel]))
        out = dict(frame=frame, observer=m.astype(np.int16), instance_id=self.ids[n], u_px=u, v_px=v,
                   ra_rad=np.mod(np.arctan2(los[:, 1], los[:, 0]), 2*math.pi), dec_rad=np.arcsin(np.clip(los[:, 2], -1, 1)),
                   range_m=r, range_rate_m_s=np.einsum('ri,ri->r', dp, dv)/r, phase_rad=phase,
                   sunlit=sunlit, earth_occluded=occluded, sun_axis_rad=sun_to_axis(self.cams, t[sel], m, ps, c))
        out.update(truth)
        return {k: a[order] for k, a in out.items()}


def sun_to_axis(cams, t, observer, sun_position, camera_position):
    """Angle between the Sun and the axis of each observer's camera (rad) at the times t."""
    axis = cams.pose(t, observer)[0][..., :, 2]; d = sun_position - camera_position
    return np.arccos(np.clip(np.einsum('ri,ri->r', axis, d)/np.linalg.norm(d, axis=1), -1, 1))


def usable(cams, observer, apparent_mag, sun_axis_rad):
    """Limits of each observer's own camera: not too faint, Sun not too close to the axis. A camera without a limit sees
    every magnitude; unknown brightness counts as too faint for one that has a limit."""
    limit = cams.limiting_mag[observer]
    return (np.isinf(limit) | (apparent_mag <= limit)) & (sun_axis_rad >= cams.sun_exclusion[observer])


def visible(rows, cams):
    """Rows a camera can see: sunlit, not behind Earth, and within the limits of that observer's camera."""
    return rows['sunlit'] & ~rows['earth_occluded'] & usable(cams, rows['observer'], rows['apparent_mag'], rows['sun_axis_rad'])


class EventTracker:
    """Per (camera, object) visibility runs -> image windows of +-pad frames.

    Runs whose gap is <= 2*pad frames are merged (their windows would touch).
    Frames count the images of each camera; total_frames, pad and batch_end_frame are one number or one for each camera.
    """

    def __init__(self, total_frames, pad=5):
        self.total = total_frames; self.pad = pad
        self.open = {}; self.events = []

    @staticmethod
    def _of(value, observer):
        return value if np.ndim(value) == 0 else value[observer].item()

    def _close(self, key, run):
        first, last = run; pad, end = self._of(self.pad, key[0]), self._of(self.total, key[0]) - 1
        self.events.append(dict(observer=int(key[0]), instance_id=int(key[1]), first_visible_frame=int(first), last_visible_frame=int(last),
                                window_start_frame=max(0, first - pad), window_end_frame=min(end, last + pad),
                                start_truncated=first - pad < 0, end_truncated=last + pad > end))

    def update(self, frame, observer, instance_id, batch_end_frame):
        if len(frame):
            order = np.lexsort((frame, instance_id, observer))
            f, o, i = frame[order], observer[order], instance_id[order]
            new_pair = np.r_[True, (o[1:] != o[:-1]) | (i[1:] != i[:-1])]
            gap = np.r_[True, (f[1:] - f[:-1]) > (2*self.pad if np.ndim(self.pad) == 0 else 2*self.pad[o[1:]])]
            starts = np.flatnonzero(new_pair | gap)
            ends = np.r_[starts[1:] - 1, len(f) - 1]
            for a, b in zip(starts, ends):
                key = (int(o[a]), int(i[a])); run = self.open.get(key)
                if run is not None and f[a] - run[1] <= 2*self._of(self.pad, key[0]):
                    run[1] = int(f[b])
                else:
                    if run is not None:
                        self._close(key, run)
                    self.open[key] = [int(f[a]), int(f[b])]
        for key in [k for k, run in self.open.items() if run[1] < self._of(batch_end_frame, k[0]) - 2*self._of(self.pad, k[0])]:
            self._close(key, self.open.pop(key))

    def finish(self):
        for key in list(self.open):
            self._close(key, self.open.pop(key))
        return sorted(self.events, key=lambda e: (e['window_start_frame'], e['observer'], e['instance_id']))

    def drain(self):
        """Events closed since the last drain (written incrementally by the runner)."""
        out, self.events = self.events, []
        return out

    def state(self):
        """Open visibility runs as JSON-friendly rows [observer, instance_id, first, last]."""
        return [[int(o), int(i), int(f), int(l)] for (o, i), (f, l) in self.open.items()]

    def restore(self, rows):
        self.open = {(int(o), int(i)): [int(f), int(l)] for o, i, f, l in rows}
