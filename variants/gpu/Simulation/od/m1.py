"""M1: one image -> light spots -> directions in the inertial frame.

detect(): 8-bit tone-mapped renders (version 1 data). detect_sensor(): linear sensor images (sensor mode, V2-13).

Inputs are the image, the camera model, the observer's own attitude and position,
a star catalogue (unit vectors) and the directions of known bodies (Earth, Moon, Sun).
There is no truth input: no masks, no target identities, no measurement table.

Order of work (each step is a plain loop over arrays, meant to be ported to C++):
  1. signal = R+G+B minus the image background; keep pixels above a threshold
  2. drop pixels inside the discs of known bodies (Earth with its atmosphere, Moon, Sun)
  3. 8-connected components from row runs with union-find
  4. a small component that contains a predicted star position is a star (a target blended with a
     star goes with it: its centroid would be wrong)
  5. join the fragments of one resolved object; weighted centroid and uncertainty
  6. pixel -> camera ray -> inertial unit vector

Pixel convention (02, section 4): u right, v down, the centre of the first pixel is (0.5, 0.5).
Camera axes: x right, y down, z forward. Attitude matrices map camera to world, row-major.
"""
import math
import numpy as np

TARGET, STAR, EDGE = 0, 1, 2  # EDGE: resolved object cut by the image border, centroid is biased

# threshold        summed 8-bit levels above background; the renderer dithers empty sky by 1 level per
#                  channel (sum 3), so a kept pixel is at least two levels up in every channel
# star_core_px     a star image has a pixel this close to its predicted position
# star_length_px   longest side of a star image, or of two touching ones; anything longer is an object
# star_glow_px     every pixel of a star image lies within this distance (stars just outside the border)
# gamma            weight = signal**gamma; 2.2 roughly undoes the display curve
# resolved_px      longest side from which a spot is treated as a resolved object
# join_gap         fragments of a resolved object closer than this fraction of its length are one object;
#                  spots of any size one dark pixel apart are always joined
# sigma_point_px   per-axis centroid error of a point-like spot
#                  (measured on the V2-04 development images; includes the unknown shape of the target)
# sigma_extent     per-axis error of a resolved object as a fraction of its length (shape and phase)
DEFAULTS = dict(threshold=5, star_core_px=1.5, star_length_px=12, star_glow_px=4.5, gamma=1.0, resolved_px=6, join_gap=0.5,
                sigma_point_px=0.41, sigma_extent=0.12)


def background_level(signal):
    """Median of a sparse pixel grid; zero for a black sky."""
    return int(np.median(signal[::16, ::16]))


def project(directions, r_world_from_camera, fx, fy, cx, cy):
    """World unit vectors -> (u, v, z); points behind the camera have z <= 0."""
    c = np.asarray(directions, dtype=np.float64).reshape(-1, 3) @ np.asarray(r_world_from_camera, dtype=np.float64)
    z = c[:, 2]
    safe = np.where(z > 1e-9, z, np.nan)
    return fx*c[:, 0]/safe + cx, fy*c[:, 1]/safe + cy, z


def directions(u, v, r_world_from_camera, fx, fy, cx, cy):
    """Pixel positions -> unit vectors in the world (inertial) frame, double precision."""
    x = (np.asarray(u, dtype=np.float64) - cx)/fx
    y = (np.asarray(v, dtype=np.float64) - cy)/fy
    n = np.sqrt(x*x + y*y + 1.0)
    r = np.asarray(r_world_from_camera, dtype=np.float64)
    return np.stack([(r[i, 0]*x + r[i, 1]*y + r[i, 2])/n for i in range(3)], axis=-1)


def _components(ys, xs):
    """8-connected labels of pixels given in raster order. Returns labels 0..n-1 in raster order of first pixel."""
    count = len(ys)
    if count == 0:
        return np.empty(0, np.int64), 0
    start = np.flatnonzero(np.r_[True, (ys[1:] != ys[:-1]) | (xs[1:] != xs[:-1] + 1)])
    stop = np.r_[start[1:], count]
    row = ys[start].tolist(); left = xs[start].tolist(); right = xs[stop - 1].tolist()
    parent = list(range(len(row)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    above = 0  # first run of the previous row that can still touch the current run
    for i in range(len(row)):
        while above < i and (row[above] < row[i] - 1 or (row[above] == row[i] - 1 and right[above] < left[i] - 1)):
            above += 1
        j = above
        while j < i and row[j] == row[i] - 1 and left[j] <= right[i] + 1:
            a, b = find(i), find(j)
            if a != b:
                parent[max(a, b)] = min(a, b)
            j += 1
    names = {}
    run_label = [names.setdefault(find(i), len(names)) for i in range(len(row))]
    return np.repeat(np.asarray(run_label, np.int64), stop - start), len(names)


def _join_fragments(box, resolved_px, join_gap):
    """Group boxes [x0, y0, x1, y1) that belong to one resolved object. Returns group index per box."""
    n = len(box); group = list(range(n)); box = [list(map(int, b)) for b in box]
    changed = True
    while changed:
        changed = False
        for i in range(n):
            if group[i] != i:
                continue
            a = box[i]; length = max(a[2] - a[0], a[3] - a[1])
            reach = join_gap*length if length >= resolved_px else 1
            for j in range(n):
                if j == i or group[j] != j:
                    continue
                b = box[j]
                if max(a[0] - b[2], b[0] - a[2]) <= reach and max(a[1] - b[3], b[1] - a[3]) <= reach:
                    box[i] = a = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                    length = max(a[2] - a[0], a[3] - a[1]); reach = join_gap*length if length >= resolved_px else 1
                    for k in range(n):
                        if group[k] == j:
                            group[k] = i
                    changed = True
    return group


def detect(image, r_world_from_camera, fx, fy, cx, cy, stars=None, bodies=None, params=None):
    """Find light spots in one image.

    image   HxWx(>=3) uint8
    stars   (n, 3) unit vectors of catalogue stars in the world frame
    bodies  (m, 4) unit vector and angular radius (rad) of each known body, margin included
    Returns a dict of equal-length arrays, brightest first:
      u, v, flux, sigma_px, pixels, peak, box (x0, y0, x1, y1), kind (TARGET, STAR or EDGE), direction
    """
    p = dict(DEFAULTS); p.update(params or {})
    signal = image[..., 0].astype(np.int32); signal += image[..., 1]; signal += image[..., 2]
    level = background_level(signal)
    return _components_to_spots(signal, level, level + p['threshold'], r_world_from_camera, fx, fy, cx, cy, stars, bodies, p)


_FREE = []  # working memory of finished calls; new memory for every image costs more than the arithmetic


def _borrow():
    """Working memory that no other call is using, also not one in another thread. Give it back with _FREE.append(); one that is not given back is only lost."""
    try:
        return _FREE.pop()
    except IndexError:
        return {}


def _scratch(work, name, shape, dtype):
    """An array out of the working memory. It holds old numbers and must not leave the function that asked for it."""
    a = work.get(name)
    if a is None or a.shape != shape or a.dtype != dtype:
        a = work[name] = np.empty(shape, dtype)
    return a


def bodies_in_view(bodies, shape, r_world_from_camera, fx, fy, cx, cy):
    """The bodies whose disc can touch the image. The others lie further from the axis than the furthest corner plus their own
    radius, so they cannot cover any pixel, and asking every pixel is not needed."""
    if bodies is None or not len(bodies):
        return None
    b = np.asarray(bodies, dtype=np.float64).reshape(-1, 4); height, width = shape
    corner = math.atan(math.hypot(max(abs(cx), abs(width - cx))/fx, max(abs(cy), abs(height - cy))/fy))
    away = np.arccos(np.clip(b[:, :3] @ np.asarray(r_world_from_camera, dtype=np.float64)[:, 2]/np.linalg.norm(b[:, :3], axis=1), -1, 1))
    b = b[~(away > b[:, 3] + corner + 1e-6)]; return b if len(b) else None


def _outside_bodies(at, width, bodies, r_world_from_camera, fx, fy, cx, cy):
    """Which flat pixel indices lie outside the discs of all known bodies."""
    ys, xs = np.divmod(at, width)
    ray = directions(xs + 0.5, ys + 0.5, r_world_from_camera, fx, fy, cx, cy)
    keep = np.ones(len(at), bool)
    for b in np.asarray(bodies, dtype=np.float64).reshape(-1, 4):
        keep &= ray @ b[:3] < math.cos(b[3])
    return keep


def _components_to_spots(signal, level, threshold, r_world_from_camera, fx, fy, cx, cy, stars, bodies, p):
    height, width = signal.shape
    at = np.flatnonzero(signal > threshold)
    if bodies is not None and len(bodies) and len(at):
        at = at[_outside_bodies(at, width, bodies, r_world_from_camera, fx, fy, cx, cy)]
    ys, xs = np.divmod(at, width)
    label, n = _components(ys, xs)
    value = (signal.ravel()[at] - level).astype(np.float64)

    box = np.empty((n, 4), np.int64)
    box[:, :2] = max(width, height); box[:, 2:] = -1
    np.minimum.at(box[:, 0], label, xs); np.minimum.at(box[:, 1], label, ys)
    np.maximum.at(box[:, 2], label, xs + 1); np.maximum.at(box[:, 3], label, ys + 1)

    # Stars: a short component with a pixel at a predicted star position, or wholly inside star glow.
    star = np.zeros(n, bool)
    if stars is not None and len(stars) and n:
        su, sv, z = project(stars, r_world_from_camera, fx, fy, cx, cy)
        r = p['star_glow_px']
        ok = (z > 1e-9) & (su > -r) & (su < width + r) & (sv > -r) & (sv < height + r)
        su, sv = su[ok], sv[ok]
        core = np.zeros(len(at), bool); glow = np.zeros(len(at), bool)
        for k in range(len(su)):
            lo, hi = np.searchsorted(ys, [math.floor(sv[k] - r), math.ceil(sv[k] + r) + 1])
            d2 = (xs[lo:hi] + 0.5 - su[k])**2 + (ys[lo:hi] + 0.5 - sv[k])**2
            core[lo:hi] |= d2 <= p['star_core_px']**2
            glow[lo:hi] |= d2 <= r*r
        length = np.maximum(box[:, 2] - box[:, 0], box[:, 3] - box[:, 1])
        star = (np.bincount(label, weights=core, minlength=n) > 0) & (length <= p['star_length_px'])
        star |= np.bincount(label, weights=~glow, minlength=n) == 0

    # Join fragments of resolved objects; stars never take part.
    index = np.arange(n); free = np.flatnonzero(~star)
    if len(free) > 1:
        index[free] = free[_join_fragments(box[free], p['resolved_px'], p['join_gap'])]
    kept, index = np.unique(index, return_inverse=True)
    group = index[label]; m = len(kept); star = star[kept]
    merged = np.empty((m, 4), np.int64); merged[:, :2] = max(width, height); merged[:, 2:] = -1
    np.minimum.at(merged[:, :2], index, box[:, :2]); np.maximum.at(merged[:, 2:], index, box[:, 2:])

    flux = np.bincount(group, weights=value, minlength=m)
    weight = value if p['gamma'] == 1.0 else value**p['gamma']
    total = np.bincount(group, weights=weight, minlength=m)
    u = np.bincount(group, weights=weight*(xs + 0.5), minlength=m)/total
    v = np.bincount(group, weights=weight*(ys + 0.5), minlength=m)/total
    pixels = np.bincount(group, minlength=m)
    peak = np.zeros(m); np.maximum.at(peak, group, value)
    length = np.maximum(merged[:, 2] - merged[:, 0], merged[:, 3] - merged[:, 1])
    resolved = length >= p['resolved_px']
    sigma = np.where(resolved, np.hypot(p['sigma_point_px'], p['sigma_extent']*length), p['sigma_point_px'])
    border = (merged[:, 0] <= 0) | (merged[:, 1] <= 0) | (merged[:, 2] >= width) | (merged[:, 3] >= height)
    kind = np.where(star, STAR, np.where(border & resolved, EDGE, TARGET))
    order = np.lexsort((u, v, -flux))
    out = dict(u=u, v=v, flux=flux, sigma_px=sigma, pixels=pixels, peak=peak, box=merged, kind=kind)
    out = {k: a[order] for k, a in out.items()}
    out['direction'] = directions(out['u'], out['v'], r_world_from_camera, fx, fy, cx, cy)
    out['sigma_rad'] = out['sigma_px']/fx  # upper bound: off axis one pixel covers a smaller angle
    return out


# Linear sensor images (V2-13). Every constant follows from the camera or from Gaussian noise unless marked "development":
# detect_snr       matched-filter signal to noise ratio of a detection; 5 leaves about 0.2 noise peaks in a 1024 x 1024 image
# star_core_px     a star is this close to its predicted position (3 sigma of the faintest centroids)
# star_excess      light above the prediction of the catalogue, as a share of it, that needs another source (0.3 mag)
# star_flux_error  assumed error of the predicted star light when it is subtracted next to a target
#                  (both may be arrays with one value per star, see od/star_removal.py)
# blend_snr        a spot next to a star stays a target only if this signal to noise ratio is left without the light of the star;
#                  off here, on in od/star_removal.py
# saturated_px     per-axis error added to a spot with clipped pixels (development)
# extra_length_px  a component longer than the light spot of its brightness by this much is a resolved object
# sigma_floor_px   per-axis error that remains for bright spots: light centre against body centre, nearby stars (development)
# sigma_blur       the same for motion blur, as a share of its standard deviation (development)
# long_blur_px     per-axis error for motion of about 5 to 8 px, wider than the weight but not yet an object with a shape (development)
SENSOR_DEFAULTS = dict(detect_snr=5.0, star_core_px=1.2, star_excess=0.3, star_flux_error=0.05, saturated_px=0.05, extra_length_px=4.0, sigma_floor_px=0.007,
                       sigma_blur=0.01, long_blur_px=0.3, blend_snr=-1e9)


FALSE_PER_PIXEL = 2e-7  # false alarms of detect_sensor() per pixel at detect_snr 5: 0.13 to 0.24 per 1024 x 1024 image, measured (V2-05)


def false_alarms_per_sr(focal_px):
    """Expected false alarms per image and steradian for a camera with this focal length in pixels."""
    return FALSE_PER_PIXEL*focal_px**2


def background_and_noise(values):
    """(level, standard deviation) of integer counts from interpolated quantiles, so rounding and a few spots do not matter."""
    values = np.asarray(values).ravel()
    if values.dtype == np.uint16:
        n = np.bincount(values); low = int(np.flatnonzero(n)[0]); n = n[low:]
    else:
        values = values.astype(np.int64); low = int(values.min()); n = np.bincount(np.minimum(values - low, 65535))
    share = np.cumsum(n)/len(values); q = []
    for want in (0.158655, 0.5, 0.841345):  # count c stands for [c - 0.5, c + 0.5)
        k = int(np.searchsorted(share, want)); before = share[k - 1] if k else 0.0
        q.append(low + k - 0.5 + (want - before)/(share[k] - before))
    return q[1], max((q[2] - q[0])/2, math.sqrt(1/12))


def _convolve(image, kernel, out=None, work=None, rows=32):
    """Separable filter. The outer r pixels lose the light beyond the border, nothing wraps. Works on a few rows at a time,
    which stay in the cache; every pixel gets its terms in the same order as in one pass over the image."""
    r = len(kernel)//2; height, width = image.shape; b = np.empty_like(image) if out is None else out
    work = {} if work is None else work; a, t = (_scratch(work, name, (rows, width), image.dtype) for name in ('rows', 'term'))
    for y0 in range(0, height, rows):
        n = min(rows, height - y0); a[:n] = 0; to = b[y0:y0 + n]; to[:] = 0
        for i, w in enumerate(kernel):
            k = i - r; lo, hi = max(y0, k), min(y0 + n, height + k)
            if lo < hi:
                x = np.multiply(image[lo - k:hi - k], w, out=t[:hi - lo]); y = a[lo - y0:hi - y0]; np.add(y, x, out=y)
        for i, w in enumerate(kernel):
            k = i - r; lo, hi = max(0, k), min(width, width + k)
            if lo < hi:
                x = np.multiply(a[:n, lo - k:hi - k], w, out=t[:n, lo:hi]); y = to[:, lo:hi]; np.add(y, x, out=y)
    return b


def _pixel_share(offset, at, sigma):
    """Share of a Gaussian spot centred at `at` in the unit pixels centred at `offset`, along one axis (3-point Gauss rule)."""
    x = offset - np.asarray(at)[:, None]; return sum(w*np.exp(-(x + h)**2/(2*sigma**2)) for w, h in ((5/18, -0.3873), (8/18, 0.0), (5/18, 0.3873)))/(math.sqrt(2*math.pi)*sigma)


def _pixel_phase_bias(offset, sigma, s2):
    """(measured, error, width) of the weighted centroid of a noiseless spot at places inside a pixel: coarse pixels pull it by up to 0.03 px.
    width: its weighted variance, which is larger for a spot that moved during the exposure."""
    true = np.linspace(-0.6, 0.6, 97); light = _pixel_share(offset, true, sigma); d = np.zeros(len(true))
    for _ in range(30):
        x = offset - d[:, None]; g = np.exp(-x*x/(2*s2))*light; d = d + 2*(g*x).sum(1)/g.sum(1)
    x = offset - d[:, None]; g = np.exp(-x*x/(2*s2))*light; return d, d - true, (g*x*x).sum(1)/g.sum(1)


def detect_sensor(image, r_world_from_camera, fx, fy, cx, cy, spot_sigma_px, electrons_per_count, stars=None, bodies=None, params=None,
                  star_flux=None, full_count=65535):
    """Find light spots in one linear, single-channel sensor image (HxW, integer counts). Same result keys as detect().

    spot_sigma_px, electrons_per_count: camera calibration (width of the lens blur, gain).
    star_flux: predicted counts of every star, from its catalogue magnitude and the camera. With it, a spot that is clearly
    brighter than the stars at its place is a target in front of them, measured after their light is subtracted.
    full_count: highest value a pixel can have.
    Point sources: matched filter with the spot shape, then a Gaussian-weighted centroid whose uncertainty follows from
    the noise and the brightness of that spot. Objects with a shape: connected pixels, as in detect().
    """
    p = dict(SENSOR_DEFAULTS); p.update(params or {}); height, width = image.shape
    bodies = bodies_in_view(bodies, image.shape, r_world_from_camera, fx, fy, cx, cy); sample = image.ravel()[::7]  # 7 shares no factor with common widths, so all columns take part
    if bodies is not None:
        sample = sample[_outside_bodies(np.arange(0, width*height, 7), width, bodies, r_world_from_camera, fx, fy, cx, cy)]
    empty = dict(u=np.zeros(0), v=np.zeros(0), flux=np.zeros(0), sigma_px=np.zeros(0), pixels=np.zeros(0, np.int64), peak=np.zeros(0),
                 box=np.zeros((0, 4), np.int64), kind=np.zeros(0, np.int64), direction=np.zeros((0, 3)), sigma_rad=np.zeros(0))
    if len(sample) < 1000:
        return empty  # the image is filled by a known body
    level, noise = background_and_noise(sample); exact = noise < 0.4  # nothing but rounding: an image without detector or photon noise
    noise = math.sqrt(1/12) if exact else noise; work = _borrow(); signal = np.subtract(image, np.float32(level), out=_scratch(work, 'signal', image.shape, np.float32), dtype=np.float32, casting='unsafe')

    # 1 objects with a shape: longer than a point source of the same brightness could be
    s2 = spot_sigma_px**2 + 1/12  # variance of the spot after pixel integration
    floor = p['detect_snr']*noise; old = {k: a for k, a in empty.items()}; shaped = np.zeros(0, bool)

    def too_long(length, flux):
        return length > 2*np.sqrt(2*s2*np.log(np.maximum(flux/(2*math.pi*s2)/floor, 1.0))) + p['extra_length_px']
    over = _scratch(work, 'over', image.shape, bool); lit = np.flatnonzero(np.greater(signal, floor, out=over))
    if star_flux is not None and len(stars) and len(lit):  # pixels where the catalogue explains the light do not glue a target to a star
        su, sv, z = project(stars, r_world_from_camera, fx, fy, cx, cy); reach = math.ceil(5*spot_sigma_px); w = np.arange(-reach, reach + 1); f = np.asarray(star_flux, dtype=np.float64)
        ok = (z > 1e-9) & (su > -reach) & (su < width + reach) & (sv > -reach) & (sv < height + reach); su, sv, f = su[ok], sv[ok], f[ok]; px, py = np.floor(su).astype(np.int64), np.floor(sv).astype(np.int64)
        light = _scratch(work, 'star light', (height + 4*reach + 2, width + 4*reach + 2), np.float64); at = (py[:, None] + w + 2*reach)[:, :, None], (px[:, None] + w + 2*reach)[:, None, :]
        ys, xs = np.divmod(lit, width); light[ys + 2*reach, xs + 2*reach] = 0; light[at] = 0  # only what is read or written below
        np.add.at(light, at,
                  f[:, None, None]*_pixel_share(w, sv - py - 0.5, spot_sigma_px)[:, :, None]*_pixel_share(w, su - px - 0.5, spot_sigma_px)[:, None, :])
        lit = lit[light[ys + 2*reach, xs + 2*reach] < 0.5*signal.ravel()[lit]]
    if bodies is not None and len(bodies) and len(lit):
        lit = lit[_outside_bodies(lit, width, bodies, r_world_from_camera, fx, fy, cx, cy)]
    if len(lit):
        ys, xs = np.divmod(lit, width); label, count = _components(ys, xs); size = np.zeros(count, np.int64); value = signal.ravel()[lit]
        for c in (xs, ys):
            low = np.full(count, width + height); high = np.full(count, -1); np.minimum.at(low, label, c); np.maximum.at(high, label, c); size = np.maximum(size, high - low + 1)
        if too_long(size, np.bincount(label, weights=value, minlength=count)).any():  # mostly touching stars: measure these as detect() does
            part = np.zeros_like(signal); keep = size[label] > p['extra_length_px']; part.ravel()[lit[keep]] = value[keep]
            old = _components_to_spots(part, 0.0, floor, r_world_from_camera, fx, fy, cx, cy, None if star_flux is not None else stars, None, DEFAULTS)
            shaped = (old['kind'] != STAR) & too_long((old['box'][:, 2:] - old['box'][:, :2]).max(1), old['flux'])

    # 2 point sources: peaks of the matched filter
    reach = math.ceil(3*math.sqrt(s2)); x = np.arange(-reach, reach + 1); kernel = np.exp(-x*x/(2*s2)); kernel /= kernel.sum()
    power = float((kernel**2).sum())**2; smooth = _convolve(signal, kernel.astype(np.float32), _scratch(work, 'smooth', image.shape, np.float32), work).ravel()
    at = np.flatnonzero(np.greater(smooth, p['detect_snr']*noise*math.sqrt(power), out=over.ravel()))
    ys, xs = np.divmod(at, width); inner = (ys > 0) & (ys < height - 1) & (xs > 0) & (xs < width - 1); at = at[inner]
    top = np.ones(len(at), bool)
    for step in (1, width - 1, width, width + 1):
        top &= (smooth[at] >= smooth[at + step]) & (smooth[at] > smooth[at - step])
    at = at[top]
    if bodies is not None and len(bodies) and len(at):
        at = at[_outside_bodies(at, width, bodies, r_world_from_camera, fx, fy, cx, cy)]
    ys, xs = np.divmod(at, width)
    for b in old['box'][shaped]:
        far = (xs < b[0] - 2) | (xs >= b[2] + 2) | (ys < b[1] - 2) | (ys >= b[3] + 2); at, ys, xs = at[far], ys[far], xs[far]

    # 3 centroid: weight = the spot itself, moved until its centre and the weighted mean agree
    n = len(at); half = reach + 1; offset = np.arange(-half, half + 1); wy, wx = ys[:, None] + offset, xs[:, None] + offset
    window = signal[np.clip(wy, 0, height - 1)[:, :, None], np.clip(wx, 0, width - 1)[:, None, :]].astype(np.float64)
    window[~(((wy >= 0) & (wy < height))[:, :, None] & ((wx >= 0) & (wx < width))[:, None, :])] = 0  # beyond the border
    du = np.zeros(n); dv = np.zeros(n)

    def weighted():
        gx = np.exp(-(offset - du[:, None])**2/(2*s2)); gy = np.exp(-(offset - dv[:, None])**2/(2*s2))
        return gx, gy, offset - du[:, None], offset - dv[:, None]
    raw = window  # the noise follows all light, also the light that is subtracted later

    def measure():
        """Settle the centres; returns flux, its variance and the per-axis variance of the position."""
        nonlocal du, dv
        for _ in range(12):
            gx, gy, ax, ay = weighted(); total = np.einsum('kyx,ky,kx->k', window, gy, gx); total = np.where(total > 0, total, np.inf)
            du = np.clip(du + 2*np.einsum('kyx,ky,kx->k', window, gy, gx*ax)/total, -limit, limit)
            dv = np.clip(dv + 2*np.einsum('kyx,ky,kx->k', window, gy*ay, gx)/total, -limit, limit)
        gx, gy, ax, ay = weighted(); scale = gx.sum(1)*gy.sum(1)/((gx**2).sum(1)*(gy**2).sum(1))
        flux = np.einsum('kyx,ky,kx->k', window, gy, gx)*scale
        if exact:  # rounding: uniform where there is light, and never more than the light itself
            variance = np.minimum(1/12, (np.maximum(flux, 0)[:, None, None]*gy[:, :, None]*gx[:, None, :]/(2*math.pi*s2))**2)
        else:
            variance = noise**2 + np.maximum(raw, 0)/electrons_per_count
        errors = []
        for wx, wy, bx, by in ((gx**2*ax**2, gy**2, gx*(1 - ax**2/s2), gy), (gx**2, gy**2*ay**2, gx, gy*(1 - ay**2/s2))):
            slope = np.einsum('kyx,ky,kx->k', window, by, bx); errors.append(np.einsum('kyx,ky,kx->k', variance, wy, wx)/np.where(slope > 0, slope, np.nan)**2)
        return flux, np.einsum('kyx,ky,kx->k', variance, gy**2, gx**2)*scale**2, np.nan_to_num(np.mean(errors, 0), nan=1.0)
    limit = 1.5; flux, flux_var, var = measure() if n else (np.zeros(0),)*3

    # 4 stars: the light of the catalogue explains the spot, or it is a noise peak on the wing of a brighter star
    star = np.zeros(n, bool)
    if stars is not None and len(stars) and n:
        su, sv, z = project(stars, r_world_from_camera, fx, fy, cx, cy); r = half + 1.0
        ok = (z > 1e-9) & (su > -r) & (su < width + r) & (sv > -r) & (sv < height + r); order = np.flatnonzero(ok)[np.argsort(sv[ok])]; su, sv = su[order], sv[order]
        u = xs + 0.5 + du; v = ys + 0.5 + dv; lo = np.searchsorted(sv, v - r); count = np.searchsorted(sv, v + r) - lo
        k = np.repeat(np.arange(n), count); i = np.arange(len(k)) - np.repeat(np.cumsum(count) - count, count) + np.repeat(lo, count)
        close = np.abs(su[i] - u[k]) < r; k, i = k[close], i[close]; d2 = (su[i] - u[k])**2 + (sv[i] - v[k])**2
        star[k[d2 <= p['star_core_px']**2]] = True
        if star_flux is not None:
            f = np.asarray(star_flux, dtype=np.float64)[order]; share = f[i]*np.exp(-d2/(4*s2)); expected = np.bincount(k, share, n)
            excess, unsure = (np.broadcast_to(np.asarray(p[key], dtype=np.float64), len(stars))[order] for key in ('star_excess', 'star_flux_error'))
            clear = flux - expected > np.maximum(p['detect_snr']*np.sqrt(flux_var), np.bincount(k, excess[i]*share, n))
            star = (star | (expected > 0.5*flux)) & ~clear
            blend = ~star & (expected > 0.1*np.sqrt(flux_var))  # targets that share their pixels with star light
            pair = blend[k]; k, i = k[pair], i[pair]
            if len(k):
                light = f[i][:, None, None]*_pixel_share(offset, sv[i] - ys[k] - 0.5, spot_sigma_px)[:, :, None]*_pixel_share(offset, su[i] - xs[k] - 0.5, spot_sigma_px)[:, None, :]
                window = window.copy(); np.subtract.at(window, k, light); limit = 2.5; flux, flux_var, var = measure()
                u = xs + 0.5 + du; v = ys + 0.5 + dv; d2 = (su[i] - u[k])**2 + (sv[i] - v[k])**2
                star |= blend & (flux < p['blend_snr']*np.sqrt(flux_var))
                var = var + np.bincount(k, (unsure[i]*f[i]/np.maximum(flux[k], 1e-9)*np.exp(-d2/(4*s2)))**2*d2/2, n)
    sigma2 = (var + p['sigma_floor_px']**2 + np.where(raw.max((1, 2)) + level >= full_count - 1, p['saturated_px'], 0)**2) if n else np.zeros(0)
    unsettled = (np.abs(du) >= limit) | (np.abs(dv) >= limit)
    if n:  # pull of the pixel grid; motion blur of variance V weakens it by exp(-2 pi^2 V)
        at, bias, width0 = _pixel_phase_bias(offset, spot_sigma_px, s2); gx, gy, ax, ay = weighted(); total = np.einsum('kyx,ky,kx->k', window, gy, gx); total = np.where(total > 0, total, np.inf); moved = []; blurs = 0.0
        for d, wy, wx in ((du, gy, gx*ax**2), (dv, gy*ay**2, gx)):
            part = d - np.round(d); m = np.clip(np.einsum('kyx,ky,kx->k', window, wy, wx)/total, 0, 0.9*s2); m0 = np.interp(part, at, width0)
            blur = np.maximum(m*s2/(s2 - m) - m0*s2/(s2 - m0), 0); blurs = blurs + blur; moved.append(d - np.interp(part, at, bias)*np.exp(-2*math.pi**2*blur))
        du, dv = moved; sigma2 = sigma2 + p['sigma_blur']**2*blurs + np.where(blurs > 2.0, p['long_blur_px'], 0)**2
    sigma = np.where(unsettled, 1.0, np.minimum(np.sqrt(sigma2), 1.0))
    u = xs + 0.5 + du; v = ys + 0.5 + dv
    glow = np.sqrt(2*s2*np.log(np.maximum(flux/(2*math.pi*s2)/noise, 1.0))) + 1
    for k in np.flatnonzero(glow > reach):  # only bright spots reach further than the filter window
        near = (np.hypot(u - u[k], v - v[k]) < glow[k]) & (flux < 0.05*flux[k]); star |= near

    edge = (u < 1.5) | (v < 1.5) | (u > width - 1.5) | (v > height - 1.5)
    box = np.stack([xs - 1, ys - 1, xs + 2, ys + 2], 1)
    out = dict(u=u, v=v, flux=flux, sigma_px=sigma, pixels=(window > 3*noise).sum((1, 2)), peak=window.max((1, 2)) if n else np.zeros(0), box=box,
               kind=np.where(star, STAR, np.where(edge, EDGE, TARGET)))
    out = {k: np.concatenate([a, old[k][shaped]]) for k, a in out.items()}; _FREE.append(work)
    order = np.lexsort((out['u'], out['v'], -out['flux'])); out = {k: a[order] for k, a in out.items()}
    out['direction'] = directions(out['u'], out['v'], r_world_from_camera, fx, fy, cx, cy); out['sigma_rad'] = out['sigma_px']/fx
    return out


def known_body(position_m, radius_m, observer_position_m, margin_rad=0.0):
    """(unit vector, angular radius) row for detect(bodies=...)."""
    d = np.asarray(position_m, dtype=np.float64) - np.asarray(observer_position_m, dtype=np.float64)
    r = math.sqrt(float(d @ d))
    return np.array([d[0]/r, d[1]/r, d[2]/r, math.asin(min(1.0, radius_m/r)) + margin_rad])
