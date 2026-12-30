"""M1 with star removal for many images at once on a graphics card: the same method as od/star_removal.py by_both(), which is the reference.

The card does what is done for every pixel, star and spot (gpu_kernels/m1.cu). Objects with a shape are rare and are measured here by od/m1.py.
Inputs are images, the attitude of the camera, its calibration, a star catalogue and known bodies. There is no truth input.
"""
import functools
import math
from pathlib import Path

import numpy as np

from od import gpu, m1, star_removal

KERNELS = Path(__file__).with_name('gpu_kernels') / 'm1.cu'
KEPT = star_removal.FRAMES          # earlier images that stay on the card between two calls
BODIES = 3                          # known bodies per image; fixed in the kernels
ROW = 12                            # numbers per spot that the kernels write
COLUMNS = ('image', 'u', 'v', 'flux', 'sigma_px', 'pixels', 'peak', 'x', 'y', 'kind')


@functools.cache
def _kernels(shape, optics):
    p, s = m1.SENSOR_DEFAULTS, star_removal; s2 = optics.spot_sigma_px**2 + 1/12
    names = dict(W=shape[1], H=shape[0], HALF=math.ceil(3*math.sqrt(s2)) + 1, BINS=int(optics.full_count) + 1, FX=float(optics.fx), FY=float(optics.fy), CX=float(optics.cx), CY=float(optics.cy),
                 SPOT=float(optics.spot_sigma_px), GAIN=float(optics.electrons_per_count), FULL=float(optics.full_count), S2=s2, SIGMA_MAG=s.SIGMA_MAG, TOLERANCE_SIGMA=s.TOLERANCE_SIGMA, POSITION_PX=s.POSITION_PX,
                 BEYOND=s.BEYOND, LIGHT_ERROR=s.LIGHT_ERROR, SEEN_SIGMA=s.SEEN_SIGMA, **{k.upper(): float(p[k]) for k in ('detect_snr', 'star_core_px', 'star_excess', 'saturated_px', 'sigma_floor_px', 'sigma_blur', 'long_blur_px')})
    return gpu.module(KERNELS, tuple(names.items()))


class Finder:
    """The images of one camera in rising time. Write up to `most` images into room(n), then call search()."""

    def __init__(self, optics, shape, stars, star_flux, most):
        self.cp = cp = gpu.cupy(); self.o, self.shape, self.pixels, self.most = optics, tuple(shape), shape[0]*shape[1], most
        self.k = _kernels(self.shape, optics); self.s2 = optics.spot_sigma_px**2 + 1/12; self.half = math.ceil(3*math.sqrt(self.s2)) + 1; self.n = len(stars)
        self.stars, self.flux = (cp.asarray(np.ascontiguousarray(x, dtype=np.float64)) for x in (stars, star_flux)); slots = KEPT + most
        self.images = cp.zeros((slots, *self.shape), cp.uint16); self.attitude, self.body = np.zeros((slots, 3, 3)), np.zeros((slots, BODIES, 5)); self.near = np.zeros(slots, np.int32)
        self.level, self.noise, self.samples = np.zeros(slots), np.zeros(slots), np.zeros(slots, np.int32); self.held = {}
        x = np.arange(1 - self.half, self.half); kernel = np.exp(-x*x/(2*self.s2)); kernel /= kernel.sum(); self.power = float((kernel**2).sum())**2; self.kernel = cp.asarray(kernel.astype(np.float32))
        self.bias = cp.asarray(np.concatenate(m1._pixel_phase_bias(np.arange(-self.half, self.half + 1), optics.spot_sigma_px, self.s2))); self.room_for = 1 << 20

    def forget(self):
        """The next images belong to another camera."""
        self.held = {}

    def room(self, n):
        return self.images[KEPT:KEPT + n]

    def _bodies(self, slots, r, bodies):
        """Rows for the kernels: the bodies whose disc can touch the image (the bound of m1.bodies_in_view) come first."""
        o, (height, width) = self.o, self.shape; b = np.zeros((len(slots), BODIES, 4)); b[..., 3] = np.nan
        for i, x in enumerate(bodies) if isinstance(bodies, list) else ():
            x = np.zeros((0, 4)) if x is None else np.asarray(x, dtype=np.float64).reshape(-1, 4)
            if len(x) > BODIES:
                raise RuntimeError(f'more than {BODIES} known bodies')
            b[i, :len(x)] = x
        if not isinstance(bodies, list):
            b[:] = bodies       # an array [image, body, 4]
        there = np.isfinite(b[..., 3]); corner = math.atan(math.hypot(max(abs(o.cx), abs(width - o.cx))/o.fx, max(abs(o.cy), abs(height - o.cy))/o.fy)); length = np.linalg.norm(b[..., :3], axis=2)
        away = np.arccos(np.clip(np.einsum('ikj,ij->ik', b[..., :3], r[:, :, 2])/np.where(length > 0, length, 1), -1, 1)); touch = there & ~(away > b[..., 3] + corner + 1e-6)
        order = np.argsort(~touch, axis=1, kind='stable'); b = np.take_along_axis(b, order[:, :, None], 1); there = np.take_along_axis(there, order, 1); self.near[slots] = touch.sum(1)
        self.body[slots] = np.concatenate([b[..., :3], *(np.where(there, np.cos(np.where(there, b[..., 3], 0) + more), 2.0)[:, :, None] for more in (0.0, 2*self.half/o.fx))], 2)     # 2: covers nothing

    def search(self, frames, t, r, bodies, earlier, keep=()):
        """Spots of the images in room(len(frames)).

        frames: name of each image; t: its time in s; r, bodies: as for by_both(), bodies in a list or as an array; earlier: for each image the names of the images that its
        star memory holds, oldest first (star_removal.remembered), or None when it is only an earlier image for others;
        keep: names that later calls need. Returns arrays, sorted by image (position in `frames`), then as detect_sensor() sorts."""
        cp, k, o, n = self.cp, self.k, self.o, len(frames); new = np.arange(KEPT, KEPT + n); held = dict(self.held); fresh = {f: KEPT + i for i, f in enumerate(frames)}; run = functools.partial(gpu.run, k)
        r = np.asarray(r, dtype=np.float64); self.attitude[new] = r; self._bodies(new, r, bodies)
        on_card = lambda x, kind=np.float64: cp.asarray(np.ascontiguousarray(x, dtype=kind))  # noqa: E731
        images, attitude, body, near = self.images, on_card(self.attitude), on_card(self.body), on_card(self.near, np.int32); level, noise, samples = on_card(self.level), on_card(self.noise), on_card(self.samples, np.int32)
        run('background', n, images, on_card(new, np.int32), attitude, body, near, level, noise, samples, block=1024, each=False)
        self.level, self.noise, self.samples = level.get(), noise.get(), samples.get(); where = {**held, **{f: s for f, s in fresh.items() if self.samples[s] >= 1000}}
        if (self.samples < 0).any():
            raise RuntimeError('the background of an image is too uneven for the program on the graphics card')
        self.time = getattr(self, 'time', {}); self.time.update(zip(frames, t)); row = np.array([i for i in range(n) if earlier[i] is not None and self.samples[new[i]] >= 1000], np.int64)
        found = self._search(row, new[row], [([where[f] for f in earlier[i] if f in where and t[i] - self.time[f] > 0.5*star_removal.STEP_S], [where[f] for f in earlier[i] if f in where]) for i in row], images, attitude, body, near, level, noise, run, on_card)
        self._keep([f for f in keep if f in where][-KEPT:], where)
        return found

    def _keep(self, frames, where):
        """Move these images to the first slots."""
        source = [where[f] for f in frames]; to = list(range(len(frames)))
        if source != to:
            for a in (self.images, self.attitude, self.body, self.near, self.level, self.noise, self.samples):
                a[to] = a[source]       # the right side is a copy
        self.held = dict(zip(frames, to)); self.time = {f: self.time[f] for f in frames}

    def _search(self, row, slots, memory, images, attitude, body, near, level, noise, run, on_card):
        cp, o, m = self.cp, self.o, len(row); snr = m1.SENSOR_DEFAULTS['detect_snr']; height, width = self.shape
        if not m:
            return self._table(np.zeros((0, len(COLUMNS))), np.zeros((0, 4), np.int64), row)
        exact = self.noise[slots] < 0.4; sigma = np.where(exact, math.sqrt(1/12), self.noise[slots]); floor = snr*sigma; slot, exact_, sigma_ = on_card(slots, np.int32), on_card(exact, np.int32), on_card(sigma)
        used = np.full((m, KEPT), -1, np.int32); visible = np.zeros(m); edge = np.full(m, 12*o.spot_sigma_px)
        for i, (old, stored) in enumerate(memory):
            used[i, :len(old)] = old
            if old:
                visible[i] = self.noise[stored[-1]]*math.sqrt(4*math.pi*self.s2)
            else:
                edge[i] = max(edge[i], math.ceil(5*o.spot_sigma_px), self.half + 1)
        used = on_card(used, np.int32); smooth = cp.empty((m, height, width), cp.float32); part = cp.empty_like(smooth)
        run('filter_columns', m*self.pixels, images, slot, level, self.kernel, part, m, block=256); run('filter_rows', m*self.pixels, part, self.kernel, smooth, m, block=256); limit = on_card(np.stack([floor, snr*sigma*math.sqrt(self.power)], 1))
        while True:
            lit, peak = cp.empty(self.room_for, cp.int32), cp.empty(self.room_for, cp.int32); found = cp.zeros(2, cp.int32)
            run('scan', m*self.pixels, images, slot, level, smooth, limit, exact_, m, lit, peak, found, self.room_for, block=256); lits, peaks = found.get().tolist()
            if max(lits, peaks) <= self.room_for:
                break
            self.room_for = 2*max(lits, peaks)
        lit, peak = cp.sort(lit[:lits]), cp.sort(peak[:peaks])

        # what the catalogue and the earlier images say about the light of every star
        flag = cp.empty(m*self.n, cp.uint8); run('star_flags', m*self.n, self.stars, self.n, slot, attitude, on_card(edge), flag, m); at = cp.flatnonzero(flag) if self.n else cp.zeros(0, cp.int64); count = len(at); star = cp.empty((count, 5))
        run('star_places', count, self.stars, self.flux, at, count, self.n, slot, attitude, star); of = at//max(self.n, 1)
        if count:
            order = cp.lexsort(cp.stack([star[:, 1], of.astype(cp.float64)])); at, star = at[order], star[order]
        first = cp.searchsorted(of, cp.arange(m + 1)).astype(cp.int32); told = cp.empty_like(star)
        run('star_memory', count, self.stars, at, count, self.n, star, first, used, on_card(visible), images, attitude, body, near, level, noise, told, block=64)

        # objects with a shape
        flag = cp.empty(lits, cp.uint8); value = cp.empty(lits, cp.float32); run('lit_flags', lits, lit, lits, images, slot, level, attitude, body, near, told, first, flag, value); some = cp.flatnonzero(flag)
        shaped, box = self._shapes(lit[some].get().astype(np.int64), value[some].get(), floor)

        # point sources
        spot = cp.empty(72*max(peaks, 1), cp.uint8); blends = cp.zeros(m, cp.int32); out = cp.empty((peaks, ROW))
        run('spots_first', peaks, peak, peaks, images, slot, level, sigma_, exact_, attitude, body, near, told, first, on_card(np.column_stack([shaped[:, 0], box]).reshape(-1, 5), np.int32), len(box), spot, blends, block=64)
        run('spots_last', peaks, peak, peaks, images, slot, level, sigma_, exact_, told, first, spot, blends, self.bias, out, block=64)
        bright = cp.flatnonzero((out[:, 9] >= 0) & (out[:, 11] > self.half - 1)); b = out[bright]
        run('in_glow', peaks, out, peaks, b[:, cp.array([1, 2, 3, 11])], cp.searchsorted(b[:, 0], cp.arange(m + 1)).astype(cp.int32))
        if len(shaped):
            out = cp.concatenate([out, on_card(np.column_stack([shaped, np.zeros((len(shaped), ROW - len(COLUMNS)))]))])
        run('stands_still', len(out), out, len(out), slot, used, told, first, images, attitude, body, near, level, noise, block=64); out = out.get()[:, :len(COLUMNS)]; x, y = out[:peaks, 7].astype(np.int64), out[:peaks, 8].astype(np.int64)
        box = np.concatenate([np.stack([x - 1, y - 1, x + 2, y + 2], 1), box]); real = out[:, 9] >= 0
        return self._table(out[real], box[real], row, slots)

    def _shapes(self, lit, value, floor):
        """Objects longer than a point source of their brightness: (rows as from the kernels, boxes)."""
        p, s2, (height, width) = m1.SENSOR_DEFAULTS, self.s2, self.shape; rows, boxes = [np.zeros((0, len(COLUMNS)))], [np.zeros((0, 4), np.int64)]
        if len(lit):
            image, at = np.divmod(lit, self.pixels); ys, xs = np.divmod(at, width); label, count = m1._components(ys + image*(height + 2), xs); size = np.zeros(count, np.int64)    # images under each other, with a gap
            for c in (xs, ys):
                low, high = np.full(count, width + height), np.full(count, -1); np.minimum.at(low, label, c); np.maximum.at(high, label, c); size = np.maximum(size, high - low + 1)
            of = np.zeros(count, np.int64); of[label] = image

            def too_long(length, flux, floor):
                return length > 2*np.sqrt(2*s2*np.log(np.maximum(flux/(2*math.pi*s2)/floor, 1.0))) + p['extra_length_px']
            for i in np.unique(of[too_long(size, np.bincount(label, weights=value, minlength=count), floor[of])]):
                part = np.zeros(self.shape, np.float32); keep = (image == i) & (size[label] > p['extra_length_px']); part.ravel()[at[keep]] = value[keep]
                s = m1._components_to_spots(part, 0.0, floor[i], np.eye(3), 1.0, 1.0, 0.0, 0.0, None, None, m1.DEFAULTS); k = (s['kind'] != m1.STAR) & too_long((s['box'][:, 2:] - s['box'][:, :2]).max(1), s['flux'], floor[i])
                rows.append(np.column_stack([np.full(k.sum(), i), *(s[c][k] for c in ('u', 'v', 'flux', 'sigma_px', 'pixels', 'peak')), s['box'][k, :2], s['kind'][k]])); boxes.append(s['box'][k])
        return np.concatenate(rows), np.concatenate(boxes)

    def _table(self, out, box, row, slots=()):
        order = np.lexsort((out[:, 1], out[:, 2], -out[:, 3], out[:, 0])); out, box = out[order], box[order]; image = out[:, 0].astype(np.int64)
        s = dict(image=row[image] if len(image) else image, u=out[:, 1], v=out[:, 2], flux=out[:, 3], sigma_px=out[:, 4], pixels=out[:, 5].astype(np.int64), peak=out[:, 6], box=box, kind=out[:, 9].astype(np.int64))
        o = self.o; x, y = (s['u'] - o.cx)/o.fx, (s['v'] - o.cy)/o.fy; a = self.attitude[np.asarray(slots, np.int64)[image]] if len(image) else np.zeros((0, 3, 3)); n = np.sqrt(x*x + y*y + 1.0)
        s['direction'] = np.stack([(a[:, i, 0]*x + a[:, i, 1]*y + a[:, i, 2])/n for i in range(3)], axis=-1); s['sigma_rad'] = s['sigma_px']/o.fx
        return s


def one_image(spots, i):
    """The spots of one image, in the form of detect_sensor()."""
    a, b = np.searchsorted(spots['image'], [i, i + 1]); return {k: x[a:b] for k, x in spots.items() if k != 'image'}
