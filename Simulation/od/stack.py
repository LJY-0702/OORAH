"""Adding several short images of one camera, and measuring trails: length, direction and centre.

add():    the frames of one batch -> one image without the camera's own motion, for M1. Knows only the images and the camera's attitude.
trails(): the spots that M1 found -> one trail each, with the motion during the exposure. There is no truth input.

Frames are moved by whole pixels: the noise of neighbouring pixels stays independent, as M1 assumes, and no value is invented between
pixels. What is left of the shift (at most half a pixel) is known for every frame: its mean is put back into the measured position
(Stack.true_position) and its spread makes the spot wider (Stack.spot_sigma).
"""
from dataclasses import dataclass
import math
import numpy as np
from od import m1

# joined_snr   smoothed light above this belongs to the same trail; 3.5 sigma joins the gaps of a faint trail, noise peaks beside it are rare
# reach        pixels this many spot sigmas around the trail take part in the fit
# star_noise   pixels with more predicted star light than this share of the noise do not take part
# edge         a trail that ends within this many spot sigmas of the image border may go on outside
# shift_bumps  share of the light by which a sum of shifted frames may differ from an even trail
JOINED_SNR, REACH, STAR_NOISE, EDGE, SHIFT_BUMPS = 3.5, 4.0, 1.0, 4.0, 0.25


@dataclass
class Stack:
    image: np.ndarray       # sum of the counts, in the pixels of the reference frame
    frames: int
    full_count: int         # value of a pixel that was full in any of the frames
    residual: object        # function (u, v) -> (mean, variance) per axis of what the whole-pixel shift left, for these positions
    spread: float           # mean of that variance over the image
    border: float           # pixels along the image border that not every frame shows
    pixels: object          # function (x0, y0, x1, y1) -> (x, y, counts, full) of the single frames there, at their exact positions

    def spot_sigma(self, one_frame):
        """Spot width of the sum for M1."""
        return math.sqrt(one_frame**2 + self.spread)

    def true_position(self, u, v):
        """Measured position in the sum -> position in the reference camera."""
        e, _ = self.residual(u, v); return np.asarray(u) + e[0], np.asarray(v) + e[1]


def _source(u, v, matrix, f, cx, cy):
    """Position in a frame of the light that the reference camera sees at (u, v). matrix: reference camera -> camera of the frame."""
    x, y = (u - cx)/f, (v - cy)/f; a, b, c = (matrix[k, 0]*x + matrix[k, 1]*y + matrix[k, 2] for k in range(3)); return f*a/c + cx, f*b/c + cy


def add(images, rotations, reference, f, cx, cy, full_count=65535):
    """images: HxW integer counts of one camera; rotations: world-from-camera of each frame; reference: that of the wanted image."""
    height, width = images[0].shape; matrices = [np.asarray(r).T @ np.asarray(reference) for r in rotations]
    total = np.zeros((height, width), np.int64); full = np.zeros((height, width), bool); y, x = np.ogrid[:height, :width]; spread = []

    def residual(u, v):
        """The mean over the pixels of a spot, because the shift can change by one pixel inside it."""
        u, v = np.atleast_1d(np.asarray(u, float)), np.atleast_1d(np.asarray(v, float)); k = np.arange(-1, 2)
        pu, pv = np.floor(u)[:, None, None] + k + .5, np.floor(v)[:, None, None] + k[:, None] + .5; e = []
        for m in matrices:
            su, sv = _source(pu, pv, m, f, cx, cy); e.append(((np.floor(su) + .5 - su).mean((1, 2)), (np.floor(sv) + .5 - sv).mean((1, 2))))
        e = np.array(e); return e.mean(0), e.var(0)
    for image, m in zip(images, matrices):
        su, sv = _source(x + .5, y + .5, m, f, cx, cy); i, j = np.floor(sv).astype(np.int64), np.floor(su).astype(np.int64)
        inside = (i >= 0) & (i < height) & (j >= 0) & (j < width); value = image[np.clip(i, 0, height - 1), np.clip(j, 0, width - 1)]
        total += np.where(inside, value, int(np.median(image[::16, ::16]))); full |= inside & (value >= full_count)  # beside the frame: its empty sky

    def pixels(x0, y0, x1, y1):
        py, px = np.mgrid[y0:y1, x0:x1] + .5; out = []
        for image, m in zip(images, matrices):
            su, sv = _source(px, py, m, f, cx, cy); i, j = np.floor(sv).astype(np.int64), np.floor(su).astype(np.int64); ok = (i >= 0) & (i < height) & (j >= 0) & (j < width)
            value = image[np.clip(i, 0, height - 1), np.clip(j, 0, width - 1)]; out.append((px + j + .5 - su, py + i + .5 - sv, value, ~ok | (value >= full_count)))
        return tuple(np.stack(o) for o in zip(*out))
    gu, gv = np.meshgrid(np.linspace(2, width - 2, 25), np.linspace(2, height - 2, 25)); border = max(float(np.abs(np.array(_source(gu, gv, m, f, cx, cy)) - (gu, gv)).max()) for m in matrices); spread = residual(gu.ravel(), gv.ravel())[1].mean()
    top = full_count*len(images); total[full] = top; return Stack(total, len(images), top, residual, float(spread), border, pixels)


_erf = np.vectorize(math.erf, otypes=[float]); _GRID = np.linspace(-6, 6, 4801); _CDF = .5*(1 + _erf(_GRID/math.sqrt(2)))


def _shape(x, y, u, v, length, angle, sigma):
    """Light per pixel of a trail with total light 1: a Gaussian spot moved evenly along its length."""
    c, s = math.cos(angle), math.sin(angle); a, b = (x - u)*c + (y - v)*s, (y - v)*c - (x - u)*s; length = max(abs(length), 1e-3)
    along = (np.interp((a + length/2)/sigma, _GRID, _CDF) - np.interp((a - length/2)/sigma, _GRID, _CDF))/length
    return along*np.exp(-b*b/(2*sigma*sigma))/(math.sqrt(2*math.pi)*sigma)


def _fit(light, x, y, noise, gain, sigma, start):
    """Weighted least squares for centre, length, direction and light. Returns (values, sigmas, light) or None."""
    p = np.array(start, float); steps = np.array([1e-3, 1e-3, 1e-3, 1e-4]); damping = 1e-3; variance = noise**2

    def solve(q):
        m = _shape(x, y, *q, sigma); w = 1/variance; total = (w*m*light).sum()/max((w*m*m).sum(), 1e-300); r = light - total*m; return m, total, r, (w*r*r).sum()
    for turn in range(3):  # the noise follows the light of the last fit
        m, total, r, chi2 = solve(p); variance = noise**2 + np.maximum(total*m, 0)/gain; m, total, r, chi2 = solve(p)
        for _ in range(25):
            j = np.stack([(_shape(x, y, *(p + np.eye(4)[k]*steps[k]), sigma) - _shape(x, y, *(p - np.eye(4)[k]*steps[k]), sigma))*total/(2*steps[k]) for k in range(4)] + [m], 1)
            a = (j.T/variance) @ j; b = (j.T/variance) @ r; moved = False
            for _ in range(8):
                d = np.linalg.lstsq(a + damping*np.diag(np.diag(a) + 1e-12), b, rcond=None)[0][:4]; d[:3] = np.clip(d[:3], -3, 3); d[3] = np.clip(d[3], -.5, .5); q = p + d; q[2] = abs(q[2]); new = solve(q)
                if new[3] < chi2:
                    moved = True; small = chi2 - new[3] < 1e-4; p = q; m, total, r, chi2 = new; damping = max(damping/5, 1e-9); break
                damping *= 5
            if not moved or small:
                break
    cov = np.linalg.pinv(a); return p, np.sqrt(np.maximum(np.diag(cov)[:4], 0)), total


def _separate(light, x, y, variance, sigma, places):
    """chi2 of still points near these places (n, 2), each with its own light: Gauss-Newton on the positions."""
    p = np.array(places, float); best = math.inf; w = 1/np.sqrt(variance)
    for _ in range(12):
        dx, dy = x[:, None] - p[:, 0], y[:, None] - p[:, 1]; m = np.exp(-(dx*dx + dy*dy)/(2*sigma*sigma))/(2*math.pi*sigma*sigma); f = np.maximum(np.linalg.lstsq(m*w[:, None], light*w, rcond=None)[0], 0); r = light - m @ f; best = min(best, float((r*r/variance).sum()))
        j = np.concatenate([m, m*f*dx/sigma**2, m*f*dy/sigma**2], 1)*w[:, None]; d = np.linalg.lstsq(j, r*w, rcond=1e-6)[0][len(p):]; p += np.clip(np.stack([d[:len(p)], d[len(p):]], 1), -.5, .5)
    return best


def _with_point(light, x, y, variance, sigma, trail, point):
    """chi2 of a trail and one still point next to it, each with its own light: damped Gauss-Newton from this trail (u, v, length, angle) and place."""
    w = 1/np.sqrt(variance); steps = np.array([1e-3, 1e-3, 1e-3, 1e-4, 1e-3, 1e-3]); p = np.r_[trail, point].astype(float); damping = 1e-3

    def shapes(q):
        return np.stack([_shape(x, y, *q[:4], sigma), np.exp(-((x - q[4])**2 + (y - q[5])**2)/(2*sigma*sigma))/(2*math.pi*sigma*sigma)], 1)

    def solve(q):
        m = shapes(q); f = np.maximum(np.linalg.lstsq(m*w[:, None], light*w, rcond=None)[0], 0); rest = (light - m @ f)*w; return m, f, rest, float(rest @ rest)
    m, f, rest, chi2 = solve(p)
    for _ in range(25):
        j = np.stack([(shapes(p + step) - shapes(p - step)) @ f/(2*step.sum()) for step in np.diag(steps)] + [m[:, 0], m[:, 1]], 1)*w[:, None]; a, b = j.T @ j, j.T @ rest; moved = False
        for _ in range(6):
            d = np.linalg.lstsq(a + damping*np.diag(np.diag(a) + 1e-12), b, rcond=None)[0][:6]; d = np.clip(d, -1, 1); d[3] = np.clip(d[3], -.3, .3); q = p + d; q[2] = abs(q[2]); new = solve(q)
            if new[3] < chi2:
                moved = True; small = chi2 - new[3] < 1e-2; p = q; m, f, rest, chi2 = new; damping = max(damping/5, 1e-9); break
            damping *= 5
        if not moved or small:
            break
    return chi2


def _second_target(light, x, y, variance, sigma, trail, places, chi2):
    """Is a trail plus a still point at one of M1's places clearly better than the trail alone? The point needs three numbers more; Schwarz's rule prices them."""
    limit = chi2 - 3*math.log(len(light))
    for u, v in places:
        near = np.hypot(x - u, y - v) < 1.5*sigma; rest = np.where(near, 0, np.maximum(light, 0)); total = rest.sum(); starts = [trail]
        if total > 0:  # the trail as the light away from this place shows it
            a, b = (rest @ x)/total, (rest @ y)/total; xx, yy, xy = (rest @ (x - a)**2)/total - sigma**2, (rest @ (y - b)**2)/total - sigma**2, (rest @ ((x - a)*(y - b)))/total
            starts.append((a, b, math.sqrt(12*max(.1, (xx + yy)/2 + math.hypot((xx - yy)/2, xy))), .5*math.atan2(2*xy, xx - yy)))
        if any(_with_point(light, x, y, variance, sigma, start, (u, v)) < limit for start in starts):
            return True
    return False


def trails(image, spots, spot_sigma_px, electrons_per_count, full_count=65535, stars=None, frames=None):
    """One row for every target of M1's result `spots`; spots on the same trail become one. Dict of arrays:
      u, v (middle of the trail), length_px, angle_rad (0 to pi: an image does not tell the direction of time), flux, length_sigma,
      angle_sigma, sigma_u, sigma_v, cut, box and members (indices of the spots).
    cut: the trail reaches the image border (or, in a sum, a part that not every frame shows). Its middle is that of the visible part and
    says little about the target; length, direction and all stated errors are NaN.
    A patch of connected light becomes one trail only when an evenly moving spot of the blur width explains it better than still points at the
    places of M1's spots (or, for a single spot, two points in its stead), and better than a trail with one still point beside it. Otherwise, and when a listed star touches the trail, M1's spots
    stay as they are, with NaN for length and direction: not measured.
    stars: (n, 3) predicted u, v and counts of the catalogue stars. Their light is subtracted, their cores are left out and separate patches.
    frames: the Stack that `image` belongs to. The fit then uses the single frames at their exact positions, so a trail is not up to a pixel
    longer or shorter by the whole-pixel shifts, and u, v need no true_position()."""
    stars = np.zeros((0, 3)) if stars is None else np.asarray(stars); image = np.asarray(image)
    height, width = image.shape; names = ('u', 'v', 'length_px', 'angle_rad', 'flux', 'sigma_u', 'sigma_v', 'length_sigma', 'angle_sigma')
    wanted = [int(k) for k in np.flatnonzero(spots['kind'] != m1.STAR)]; s = math.sqrt(spot_sigma_px**2 + 1/12)  # spot_sigma_px: of one frame when frames is given
    if not wanted:
        return dict({k: np.zeros(0) for k in names}, cut=np.zeros(0, bool), box=np.zeros((0, 4), np.int64), members=[])
    count = 1 if frames is None else frames.frames; wide = s if frames is None else math.sqrt(s*s + frames.spread)  # spot in the sum
    level, noise = m1.background_and_noise(image.ravel()[::7]); signal = image.astype(np.float64) - level
    peak = 1/(2*math.pi*wide**2); core = np.zeros(len(stars)); near = stars[:, 2]*peak > STAR_NOISE*noise; core[near] = wide*np.sqrt(2*np.log(stars[near, 2]*peak/(STAR_NOISE*noise)))  # radius where a star is as strong as the noise
    blocked = np.zeros(image.shape, bool); reach = math.ceil(5*wide)
    for (a, b, f), radius in zip(stars, core):
        if a > -reach and b > -reach and a < width + reach and b < height + reach and f*peak > .1*noise:
            x0, x1, y0, y1 = max(0, int(a) - reach), min(width, int(a) + reach + 1), max(0, int(b) - reach), min(height, int(b) + reach + 1); d2 = (np.arange(x0, x1) + .5 - a)**2 + ((np.arange(y0, y1) + .5 - b)**2)[:, None]
            signal[y0:y1, x0:x1] -= f*peak*np.exp(-d2/(2*wide*wide)); blocked[y0:y1, x0:x1] |= d2 < radius**2
    reach = math.ceil(3*s); g = np.exp(-np.arange(-reach, reach + 1)**2/(2*s*s)); g /= g.sum(); smooth = m1._convolve(signal, g); floor = JOINED_SNR*noise*float((g*g).sum())
    ys, xs = np.nonzero((smooth > floor) & ~blocked); label, _ = m1._components(ys, xs); owner = np.full(image.shape, -1, np.int64); owner[ys, xs] = label
    order = np.argsort(label, kind='stable'); first = np.searchsorted(label[order], np.arange(label.max() + 2)) if len(label) else np.zeros(1, int)
    parts = {}
    for k in wanted:
        i, j = min(height - 1, max(0, int(spots['v'][k]))), min(width - 1, max(0, int(spots['u'][k]))); touch = owner[max(0, i - 1):i + 2, max(0, j - 1):j + 2]; touch = touch[touch >= 0]
        parts.setdefault(int(touch[0]) if len(touch) else -1 - k, []).append(k)
    out = []

    def leave(members):
        for k in members:
            u, v = float(spots['u'][k]), float(spots['v'][k])
            if frames is not None:
                a, b = frames.true_position(u, v); u, v = float(a[0]), float(b[0])
            out.append(((u, v, math.nan, math.nan, float(spots['flux'][k]), float(spots['sigma_px'][k]), float(spots['sigma_px'][k]), math.nan, math.nan), tuple(spots['box'][k]), [k], bool(spots['kind'][k] == m1.EDGE)))
    for name, members in parts.items():
        if name < 0:
            leave(members); continue
        own = order[first[name]:first[name + 1]]; px, py, w = xs[own] + .5, ys[own] + .5, smooth[ys[own], xs[own]]
        u, v = (px @ w)/w.sum(), (py @ w)/w.sum(); dx, dy = px - u, py - v; xx, yy, xy = ((w*q).sum()/w.sum() for q in (dx*dx, dy*dy, dx*dy))
        angle = .5*math.atan2(2*xy, xx - yy); along = dx*math.cos(angle) + dy*math.sin(angle); length = max(1.0, float(along.max() - along.min()) + 1 - 2*math.sqrt(2)*s)
        pad = REACH*s + 1; x0, x1, y0, y1 = max(0, int(px.min() - pad)), min(width, int(px.max() + pad) + 1), max(0, int(py.min() - pad)), min(height, int(py.max() + pad) + 1)
        gy, gx = np.mgrid[y0:y1, x0:x1] + .5; cut = np.s_[y0:y1, x0:x1]; other = (owner[cut] >= 0) & (owner[cut] != name); beside = np.abs((gy - v)*math.cos(angle) - (gx - u)*math.sin(angle)) < 2*pad
        use = beside & ~blocked[cut] & ~other & (image[cut] < full_count)  # clipped pixels say nothing about the shape, other patches are other targets
        if use.sum() < 8:
            leave(members); continue
        starts = (angle,) if length > 4*s else (angle, angle + math.pi/2); light = signal[cut][use]; variance = noise**2 + np.maximum(smooth[cut][use], 0)/electrons_per_count; fit = lambda *a: min((_fit(*a[:-1], (*a[-1], x)) for x in starts), key=lambda z: ((a[0] - z[2]*_shape(a[1], a[2], *z[0], a[5]))**2).sum())  # noqa: E731
        p, sd, flux = fit(light, gx[use], gy[use], noise, electrons_per_count, wide, (u, v, length)); chi2 = float(((light - flux*_shape(gx[use], gy[use], *p, wide))**2/variance).sum()); c, h = np.array([math.cos(p[3]), math.sin(p[3])]), p[2]/2
        # listed star on the trail or at its end: part of the light is hidden
        to = stars[:, :2] - p[:2]; gap = np.hypot(np.maximum(np.abs(to @ c) - h, 0), to[:, 1]*c[0] - to[:, 0]*c[1]); starry = bool(((gap < core + wide) & (core > 0)).any())
        if len(members) > 1:
            places = np.stack([spots['u'][members], spots['v'][members]], 1)
            split = chi2 > _separate(light, gx[use], gy[use], variance, wide, places)
            if not split:  # in a sum the whole-pixel shifts leave bumps of up to about this share of the light, which are no second target
                loose = variance if frames is None else variance + (SHIFT_BUMPS*np.maximum(smooth[cut][use], 0))**2; split = _second_target(light, gx[use], gy[use], loose, wide, p, places, float(((light - flux*_shape(gx[use], gy[use], *p, wide))**2/loose).sum()))
        else:  # two points need one number more than a trail; Schwarz's rule prices it
            split = p[2] > 2*math.sqrt(2*math.log(2))*wide and chi2 > _separate(light, gx[use], gy[use], variance, wide, [p[:2] - c*p[2]/math.sqrt(12), p[:2] + c*p[2]/math.sqrt(12)]) + math.log(use.sum())
        if split or starry:
            leave(members); continue
        if frames is not None:  # again with the exact positions of the single frames
            fx, fy, value, bad = frames.pixels(x0, y0, x1, y1); keep = use & ~bad; e = frames.true_position(p[0], p[1]); starts = (p[3],)
            p, sd, flux = fit((value - ((image[cut] - signal[cut])/count)[None])[keep], fx[keep], fy[keep], noise/math.sqrt(count), electrons_per_count, s, (float(e[0][0]), float(e[1][0]), p[2]))
        ends = p[:2] + np.outer((-.5, .5), (p[2]*math.cos(p[3]), p[2]*math.sin(p[3]))); margin = EDGE*s + (0 if frames is None else frames.border); cut = bool((ends < margin).any() or (ends > np.array([width, height]) - margin).any())
        values = (p[0], p[1], math.nan, math.nan, flux*count, *[math.nan]*4) if cut else (p[0], p[1], p[2], p[3] % math.pi, flux*count, *sd)
        out.append((values, (x0, y0, x1, y1), members, cut))
    out.sort(key=lambda o: -o[0][4]); return dict({k: np.array([o[0][i] for o in out]) for i, k in enumerate(names)}, cut=np.array([o[3] for o in out], bool), box=np.array([o[1] for o in out], np.int64).reshape(-1, 4), members=[o[2] for o in out])
