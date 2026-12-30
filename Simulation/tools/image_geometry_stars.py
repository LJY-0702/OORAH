"""Star part of tools/verify_image_geometry.py (V2-16): are the stars where the catalogue says, and as bright?

By hand formulas only (sine, cosine, tangent); nothing from Astropy, the renderer or the sensor scene.
  direction    (cos dec cos ra, cos dec sin ra, sin dec) from the Hipparcos position of 1991.25 (ICRS)
  corrections  what docs 02 section 7 says the simulation applies: proper motion from 1991.25 to the scenario's epoch, parallax, and the
               aberration by the Earth's motion plus the first observer's at the start (one set of directions for all observers and times).
               No precession: ICRS axes do not follow the equinox. Left out here: bending of light by the Sun (under 0.02" beyond 26 deg from it)
               and the second order of aberration (0.001").
  image        spots found in the stored picture without the catalogue: v1 `rgb/`, sensor mode `sensor/`; then matched by position.
The angle between two stars in one picture is also compared with the haversine formula; that does not depend on the attitude at all.
"""
from datetime import datetime, timezone
import json
import math
import numpy as np
from PIL import Image

ARCSEC = math.radians(1/3600); LIGHT = 299792458.0; AU = 149597870700.0
MATCH_PX, CLEAR_PX, SURE_SNR, AIR_M = 4.0, 8.0, 10.0, 120e3
EARTH_A, MOON_M, SUN_M = 6378137.0, 1737.4e3, 695.7e6


def read_fits(path, limit):
    """Hipparcos main catalogue as the FITS table of the project cache: the unrounded columns H8 and H9, not the mirror's own ra and dec."""
    raw = path.read_bytes(); at = 0; head = {}
    for _ in range(2):  # primary header, table header
        head = {}
        while 'END' not in head:
            for k in range(at, at + 2880, 80):
                card = raw[k:k + 80].decode('ascii'); head[card[:8].strip()] = card[10:].split('/')[0].strip().strip("'").strip() if card[8:10] == '= ' else ''
            at += 2880
    kinds = dict(J='>i4', I='>i2', D='>f8', E='>f4', A='S'); names = []
    for i in range(1, int(head['TFIELDS']) + 1):
        form = head[f'TFORM{i}']; count = form[:-1] or '1'; names.append((head[f'TTYPE{i}'], kinds[form[-1]] + (count if form[-1] == 'A' else '')))
    t = np.frombuffer(raw, np.dtype(names), int(head['NAXIS2']), at); text = lambda n: np.array([math.nan if x.strip() in (b'', b'null') else float(x) for x in t[n]])  # noqa: E731
    table = dict(hip=t['hip_number'].astype(int), ra=text('ra_deg'), dec=text('dec_deg'), pm_ra=t['pm_ra'].astype(float), pm_dec=t['pm_dec'].astype(float), parallax=t['parallax'].astype(float), vmag=t['vmag'].astype(float))
    with np.errstate(invalid='ignore'):  # the simulation leaves out stars without a positive parallax
        keep = np.all([np.isfinite(v) for v in table.values()], axis=0) & (table['parallax'] > 0) & (table['vmag'] <= limit)
    return {k: v[keep] for k, v in table.items()}


def read_catalogue(run, fits, limit):
    """(table, where it comes from, its faintest magnitude)."""
    if fits and fits.is_file():
        return read_fits(fits, limit), str(fits), limit
    file = run.folder/'native/environment/starfield/catalogue.json'
    if not file.is_file():
        return None, None, None
    rows = json.loads(file.read_text(encoding='utf-8')); names = dict(hip='hip', ra='ra_deg', dec='dec_deg', pm_ra='pm_ra_cosdec_mas_yr', pm_dec='pm_dec_mas_yr', parallax='parallax_mas', vmag='vmag')
    table = {k: np.array([r[v] for r in rows]) for k, v in names.items()}; keep = table['vmag'] <= limit; return {k: v[keep] for k, v in table.items()}, str(file), min(limit, 6.0)


def years_after_j2000(epoch):
    t = datetime.fromisoformat(epoch.replace('Z', '+00:00')); return ((t if t.tzinfo else t.replace(tzinfo=timezone.utc)) - datetime(2000, 1, 1, 12, tzinfo=timezone.utc)).total_seconds()/86400/365.25


def earth_place(years):
    """Earth's place relative to the Sun (m), axes of J2000: the Astronomical Almanac's short formula for the Sun, good to 0.01 deg."""
    n = years*365.25; g = math.radians(357.528 + .9856003*n); mean = 280.460 + .9856474*n - 3.82394e-5*n  # last term: from the equinox of date back to J2000
    l = math.radians(mean + 1.915*math.sin(g) + .020*math.sin(2*g)); r = (1.00014 - .01671*math.cos(g) - .00014*math.cos(2*g))*AU; tilt = math.radians(23.4393)  # noqa: E741
    return -r*np.array([math.cos(l), math.cos(tilt)*math.sin(l), math.sin(tilt)*math.sin(l)])


def earth_velocity(years):
    h = .5/365.25; return (earth_place(years + h) - earth_place(years - h))/86400


def unit_vector(ra_deg, dec_deg):
    a, d = np.radians(ra_deg), np.radians(dec_deg); return np.stack([np.cos(d)*np.cos(a), np.cos(d)*np.sin(a), np.sin(d)], -1)


def apparent(table, epoch, velocity, motion=True):
    """Directions in which the first observer sees the stars at the start. motion=False: catalogue positions of 1991.25 left as they are."""
    a, d = np.radians(table['ra']), np.radians(table['dec']); s = unit_vector(table['ra'], table['dec']); years = years_after_j2000(epoch)
    east = np.stack([-np.sin(a), np.cos(a), 0*a], -1); north = np.stack([-np.sin(d)*np.cos(a), -np.sin(d)*np.sin(a), np.cos(d)], -1); mas = ARCSEC/1000
    if motion:
        s = s + (years + 8.75)*mas*(table['pm_ra'][:, None]*east + table['pm_dec'][:, None]*north)
    s = s - table['parallax'][:, None]*mas*earth_place(years)/AU + (earth_velocity(years) + velocity)/LIGHT; return s/np.linalg.norm(s, axis=1, keepdims=True)


def precession(epoch):
    """Rotation from the axes of J2000 to the equator and equinox of date: what a table for the wrong axes would add."""
    t = years_after_j2000(epoch)/100; z1, z2, th = (math.radians((a*t + b*t*t)/3600) for a, b in ((2306.2181, .30188), (2306.2181, 1.09468), (2004.3109, -.42665)))
    z = lambda x: np.array([[math.cos(x), math.sin(x), 0], [-math.sin(x), math.cos(x), 0], [0, 0, 1]])  # noqa: E731
    return z(-z2) @ np.array([[math.cos(th), 0, -math.sin(th)], [0, 1, 0], [math.sin(th), 0, math.cos(th)]]) @ z(-z1)


def haversine(ra1, dec1, ra2, dec2):
    """Angle between two sky positions (rad)."""
    return 2*np.arcsin(np.sqrt(np.sin((dec2 - dec1)/2)**2 + np.cos(dec1)*np.cos(dec2)*np.sin((ra2 - ra1)/2)**2))


# ---------------------------------------------------------------- spots in one picture

def spread(a, reach, pick):
    """Largest (or summed) value of each pixel's square neighbourhood."""
    for axis in (0, 1):
        b = np.pad(a, [(reach, reach) if k == axis else (0, 0) for k in (0, 1)], constant_values=0 if pick is np.add else -np.inf); a = pick.reduce([b[i:i + a.shape[0]] if axis == 0 else b[:, i:i + a.shape[1]] for i in range(2*reach + 1)])
    return a


def spots(task):
    """[u, v, light, signal to noise, saturated] of every compact spot, the noise of the picture, and the boxes of the targets."""
    observer, frame, mask_file, image_file, sensor = task; raw = np.asarray(Image.open(image_file)).astype(float); picture = raw[..., :3].sum(-1) if raw.ndim == 3 else raw; h, w = picture.shape; size, s = (2.0, 2.0) if sensor is None else (sensor['sigma'], sensor['sigma'] + .3)
    n = max(16, min(64, min(h, w)//6)); blocks = [picture[y:y + n, x:x + n] for y in range(0, h, n) for x in range(0, w, n)]; level = np.array([np.median(b) for b in blocks]).reshape(-(-h//n), -(-w//n)); noise = max(1.4826*float(np.median([np.median(np.abs(b - np.median(b))) for b in blocks])), .3 if sensor else 1.0)
    flat = picture - np.repeat(np.repeat(level, n, 0), n, 1)[:h, :w]; smooth = spread(flat, 1, np.add) + np.arange(h*w).reshape(h, w)*1e-9; low = (5*noise*3 if sensor else 60.0); found = []; reach = math.ceil(4*s); near = 5 if sensor is None else 3
    ys, xs = np.nonzero((smooth > low) & (smooth >= spread(smooth, 3, np.maximum))); inner = (ys >= reach + 3) & (ys < h - reach - 3) & (xs >= reach + 3) & (xs < w - reach - 3)
    for y0, x0 in zip(ys[inner], xs[inner]):
        part = picture[y0 - reach - 3:y0 + reach + 4, x0 - reach - 3:x0 + reach + 4]; y, x = np.indices(part.shape); y, x = y + y0 - reach - 2.5, x + x0 - reach - 2.5; u, v = x0 + .5, y0 + .5; far = np.hypot(x - u, y - v); ring = part[(far > near + 1.5)]; light = part - np.median(ring)
        for _ in range(40):
            weight = np.exp(-((x - u)**2 + (y - v)**2)/(2*s*s)); hit = (weight*light).sum()
            if hit <= 0:
                break
            du, dv = 2*(weight*light*(x - u)).sum()/hit, 2*(weight*light*(y - v)).sum()/hit; u, v = u + du, v + dv
            if abs(du) + abs(dv) < 1e-4 or math.hypot(u - x0 - .5, v - y0 - .5) > 3:
                break
        if hit <= 0 or math.hypot(u - x0 - .5, v - y0 - .5) > 3:
            continue
        inside = np.hypot(x - u, y - v) <= near + size/2; found.append([u, v, float(light[inside].sum()), hit/(noise*math.sqrt((weight**2).sum())), bool(sensor and part[inside].max() >= sensor['top'])])
    rgb = np.asarray(Image.open(mask_file)); mask = rgb if rgb.ndim == 2 else rgb[..., 0].astype(int) + 256*rgb[..., 1].astype(int); ys, xs = np.nonzero(mask); labels = mask[ys, xs]
    boxes = [[xs[k].min(), ys[k].min(), xs[k].max() + 1, ys[k].max() + 1] for k in (labels == i for i in np.unique(labels))]; return [(observer, frame, np.array(found).reshape(-1, 5), noise, np.array(boxes, float).reshape(-1, 4))]


# ---------------------------------------------------------------- one run

def covered(run, theory, t, m, rays):
    """True where the ray passes close to the Earth (with its glowing air), the Moon, the Sun or another observer satellite."""
    n = theory.n; _, c = theory.camera(np.array([t]), np.array([m])); c = c[0]; k = np.maximum(-(rays @ c), 0); out = np.linalg.norm(c + k[:, None]*rays, axis=1) < EARTH_A + AIR_M; pixel = 1/theory.f[m]; motion = run.world['motion']
    for entity, radius in [(n + theory.m + 1, MOON_M), (n + theory.m, SUN_M)] + [(n + i, motion[n + i]['radius_m'] if len(motion) > n + i else 5.0) for i in range(theory.m) if i != m]:
        d = theory.position(np.array([t]), np.array([entity]))[0] - c; r = np.linalg.norm(d); out |= rays @ d/r > math.cos(min(math.pi, math.atan(radius/r) + (30 if radius == SUN_M else CLEAR_PX)*pixel))
    return out


def rays_of(theory, t, m, u, v):
    from_camera = np.stack([(u - theory.size[m, 0]/2)/theory.f[m], (v - theory.size[m, 1]/2)/theory.f[m], np.ones_like(u)], -1); q, _ = theory.camera(np.array([t]), np.array([m])); return theory.turn(q, from_camera/np.linalg.norm(from_camera, axis=1, keepdims=True))


def match(run, theory, pictures, table, sky, mirror=False, still=None):
    """Compare the spots of every picture with the catalogue. sky: directions; still: the same without proper motion."""
    rows, count = [], dict(expected=0, missing=0, extra=0, spots=0, in_picture=0, left_out=dict(border=0, near_target=0, covered=0, blended=0, faint=0)); lost = []
    for m, frame, found, noise, boxes in pictures:
        t = frame/theory.fps; w, h = theory.size[m]; q, _ = theory.camera(np.array([t]), np.array([m]))

        def project(d):
            c = theory.turn(q*[-1, -1, -1, 1], d); z = np.where(c[:, 2] > 0, c[:, 2], np.nan); u = theory.f[m]*c[:, 0]/z; return (-u if mirror else u) + w/2, theory.f[m]*c[:, 1]/z + h/2
        u, v = project(sky); edge = math.ceil(4*(2 if run.sensor is None else run.sensor['sigma'] + .3)) + 5
        with np.errstate(invalid='ignore'):
            k = np.flatnonzero((u > -20) & (u < w + 20) & (v > -20) & (v < h + 20))
        u, v, mag = u[k], v[k], table['vmag'][k]; inner = (u > edge) & (u < w - edge) & (v > edge) & (v < h - edge); near = lambda x, y: ((x[:, None] > boxes[:, 0] - CLEAR_PX) & (x[:, None] < boxes[:, 2] + CLEAR_PX) & (y[:, None] > boxes[:, 1] - CLEAR_PX) & (y[:, None] < boxes[:, 3] + CLEAR_PX)).any(1)  # noqa: E731
        shut = covered(run, theory, t, m, rays_of(theory, t, m, u, v)); free = inner & ~near(u, v) & ~shut; fu, fv = found[:, 0], found[:, 1]; ok = ~near(fu, fv) & ~covered(run, theory, t, m, rays_of(theory, t, m, fu, fv)) & (fu > edge) & (fu < w - edge) & (fv > edge) & (fv < h - edge)
        if run.sensor is None:
            sure = np.ones(len(k), bool); firm = np.ones(len(found), bool)
        else:
            sure = run.sensor['zero_e']*10**(-.4*mag)/run.sensor.get('gain', 1)/(noise*math.sqrt(4*math.pi*(run.sensor['sigma']**2 + 1/12))) >= SURE_SNR; firm = found[:, 3] >= SURE_SNR
        apart = np.hypot(u[:, None] - u, v[:, None] - v); np.fill_diagonal(apart, np.inf); mixed = ((apart < CLEAR_PX) & (mag < mag[:, None] + 3.25)).any(1)  # a neighbour with 5 % of the light
        far = np.hypot(fu[:, None] - u, fv[:, None] - v) if len(k) and len(found) else np.full((len(found), len(k)), np.inf); wanted = free & sure & ~mixed; mate = np.where(np.isfinite(far.min(0, initial=np.inf)), far.argmin(0) if len(found) else 0, -1); hit = far.min(0, initial=np.inf) <= MATCH_PX
        left = (u >= 0) & (u < w) & (v >= 0) & (v < h); count['in_picture'] += int(left.sum())
        for name, bad in (('border', ~inner), ('near_target', near(u, v)), ('covered', shut), ('blended', mixed), ('faint', ~sure)):  # the first reason counts
            count['left_out'][name] += int((left & bad).sum()); left &= ~bad
        count['expected'] += int(wanted.sum()); count['missing'] += int((wanted & ~hit).sum()); lone = ok & firm & ~(far.min(1, initial=np.inf) <= MATCH_PX); count['spots'] += int((ok & firm).sum()); count['extra'] += int(lone.sum())
        for i in np.flatnonzero(lone)[:3]:
            d = rays_of(theory, t, m, fu[i:i + 1], fv[i:i + 1])[0]; count.setdefault('extra_examples', []).append(dict(observer=run.ids[m], frame=int(frame), u=round(float(fu[i]), 2), v=round(float(fv[i]), 2), ra_deg=round(math.degrees(math.atan2(d[1], d[0])) % 360, 2), dec_deg=round(math.degrees(math.asin(d[2])), 2), snr=round(float(found[i, 3]), 1)))
        lost += [dict(observer=run.ids[m], frame=int(frame), hip=int(table['hip'][k[i]]), vmag=float(mag[i]), u=round(float(u[i]), 2), v=round(float(v[i]), 2)) for i in np.flatnonzero(wanted & ~hit)[:3]]
        i = np.flatnonzero(wanted & hit); j = mate[i]; a, b = (project(still[k[i]]) if still is not None else (u[i], v[i]))
        rows += [np.stack([np.full(len(i), m), np.full(len(i), frame), k[i], u[i], v[i], found[j, 0], found[j, 1], found[j, 2], found[j, 3], found[j, 4], u[i] - a, v[i] - b], 1)] if len(i) else []
    a = np.concatenate(rows) if rows else np.zeros((0, 12)); return dict(zip(('observer', 'frame', 'star', 'u', 'v', 'mu', 'mv', 'light', 'snr', 'clipped', 'pm_u', 'pm_v'), a.T)), count, lost


def fit(theory, r):
    """Shift, roll, scale (px at the image edge) and the share of the proper motion that is wrong; with uncertainties."""
    m = r['observer'].astype(int); half = theory.size[m, 0]/2; x, y = (r['u'] - theory.size[m, 0]/2)/half, (r['v'] - theory.size[m, 1]/2)/half; one, zero = np.ones(len(x)), np.zeros(len(x)); a = np.concatenate([np.stack([one, zero, -y, x, r['pm_u']], 1), np.stack([zero, one, x, y, r['pm_v']], 1)])
    b = np.concatenate([r['mu'] - r['u'], r['mv'] - r['v']]); good = np.ones(len(b), bool)
    for _ in range(4):
        value = np.linalg.lstsq(a[good], b[good], rcond=None)[0]; rest = b - a @ value; good = np.abs(rest) <= max(1e-9, 5*1.4826*np.median(np.abs(rest)))
    part = a*(rest*good)[:, None]; ids = np.unique(np.tile(r['star'], 2), return_inverse=True)[1]; g = np.zeros((ids.max() + 1, 5)); np.add.at(g, ids, part); inverse = np.linalg.pinv(a[good].T @ a[good])
    return dict(zip(('shift_u_px', 'shift_v_px', 'roll_px', 'scale_px', 'motion_share'), zip(value.tolist(), np.sqrt(np.maximum(np.diag(inverse @ (g.T @ g) @ inverse), 0)).tolist())))


def judge(theory, r, count, limits):
    """(names of missed limits, fit)."""
    if not count['expected']:
        return ['stars_missing'] if count['extra'] > 5 else [], None
    failed = ['stars_missing']*(count['missing'] > max(1, .01*count['expected'])) + ['stars_extra']*(count['extra'] > max(1, .01*count['spots'])); use = r['clipped'] == 0
    if use.sum() < 10:
        return failed + ['stars_missing']*(not failed), None
    f = fit(theory, {k: v[use] for k, v in r.items()}); e = np.hypot(r['mu'] - r['u'], r['mv'] - r['v'])[use]; over = lambda n, limit: abs(f[n][0]) > max(limit, 3*f[n][1])  # noqa: E731
    return failed + ['stars_p99']*(not np.percentile(e, 99) <= limits['p99']) + ['stars_shift']*(over('shift_u_px', limits['shift']) or over('shift_v_px', limits['shift'])) + ['stars_roll']*over('roll_px', limits['edge']) + ['stars_scale']*over('scale_px', limits['edge']) + ['stars_epoch']*(abs(f['motion_share'][0]) > max(.3, 4*f['motion_share'][1])), f


def pairs(theory, r, table, sky):
    """Angles between two stars of one picture: from the pixels alone, against the haversine formula with the catalogue."""
    ra, dec = np.arctan2(sky[:, 1], sky[:, 0]), np.arcsin(np.clip(sky[:, 2], -1, 1)); error, plain, size = [], [], []
    for key in np.unique(r['observer']*1e9 + r['frame']):
        k = np.flatnonzero((r['observer']*1e9 + r['frame'] == key) & (r['clipped'] == 0)); k = k[np.argsort(-r['light'][k])][:30]; m = int(r['observer'][k[0]]) if len(k) else 0
        if len(k) < 2:
            continue
        d = np.stack([(r['mu'][k] - theory.size[m, 0]/2)/theory.f[m], (r['mv'][k] - theory.size[m, 1]/2)/theory.f[m], np.ones(len(k))], 1); i, j = np.triu_indices(len(k), 1); s = r['star'][k].astype(int); a, b = s[i], s[j]
        seen = np.arctan2(np.linalg.norm(np.cross(d[i], d[j]), axis=1), (d[i]*d[j]).sum(1)); true = haversine(ra[a], dec[a], ra[b], dec[b]); size.append(true); error.append(seen - true); plain.append(seen - haversine(*(np.radians(table[n][x]) for x in (a, b) for n in ('ra', 'dec'))))
    if not error:
        return dict(count=0)
    e, p = np.abs(np.concatenate(error))/ARCSEC, np.abs(np.concatenate(plain))/ARCSEC; q = np.percentile(e, [50, 95, 99]); size = np.degrees(np.concatenate(size))
    return dict(count=len(e), smallest_deg=round(float(size.min()), 2), largest_deg=round(float(size.max()), 2), **{f'{n}_arcsec': round(float(x), 2) for n, x in zip(('median', 'p95', 'p99'), q)}, median_arcsec_plain_catalogue=round(float(np.median(p)), 2))


def brightness(r, table, sensor):
    """Slope of log10(light) against magnitude (theory -0.4), over well separated, unsaturated stars."""
    k = (r['clipped'] == 0) & (r['snr'] >= 20) & (r['light'] > 0); mag, light = table['vmag'][r['star'][k].astype(int)], r['light'][k]
    if k.sum() < 10 or np.ptp(mag) < 1:
        return dict(count=int(k.sum()))
    x, y = mag - mag.mean(), np.log10(light); slope = float((x*y).sum()/(x*x).sum()); rest = y - y.mean() - slope*x; out = dict(count=int(k.sum()), magnitudes=[round(float(mag.min()), 2), round(float(mag.max()), 2)], slope=round(slope, 4), slope_uncertainty=round(float(np.sqrt((rest**2).sum()/max(1, len(x) - 2)/(x*x).sum())), 4), scatter_mag=round(float(2.5*rest.std()), 3))
    if sensor:
        ratio = light*sensor.get('gain', 1)/(sensor['zero_e']*10**(-.4*mag)); out['light_of_expected'] = round(float(np.median(ratio)), 4)
    return out


def check(run, pictures, fits, limits):
    """Star section of the report, names of missed limits."""
    theory = run.theory; limit = 6.0
    if run.sensor:
        info = json.loads((run.folder/'native/sensor.json').read_text(encoding='utf-8')); limit = info.get('star_limit_mag', 99.0)
    table, source, deepest = read_catalogue(run, fits, limit)
    if table is None or not len(table['hip']) or 'epoch_utc' not in run.scenario:
        return dict(status='no_catalogue', pictures=0), []
    epoch = run.scenario['epoch_utc']; first = run.scenario['observers'][0]['initial_state']; velocity = np.array(first['velocity_m_s'], float); sky, still = apparent(table, epoch, velocity), apparent(table, epoch, velocity, motion=False); r, count, lost = match(run, theory, pictures, table, sky, still=still); shallow = deepest < limit
    failed, f = judge(theory, r, dict(count, extra=0) if shallow else count, limits); out = dict(status='checked' if count['expected'] else 'no_stars', pictures=len(pictures), catalogue=source, faintest_magnitude=round(float(deepest), 2), stars_in_catalogue=len(sky), epoch_utc=epoch, years_of_motion=round(years_after_j2000(epoch) + 8.75, 2), in_picture=count['in_picture'], left_out=count['left_out'], expected=count['expected'], matched=count['expected'] - count['missing'], missing=count['missing'], spots=count['spots'], extra=None if shallow else count['extra'], missing_examples=lost[:10], extra_examples=count.get('extra_examples', [])[:10])
    speed = max(np.linalg.norm(np.array(o['initial_state']['velocity_m_s']) - velocity) for o in run.scenario['observers']); out['shared_direction_error_arcsec'] = round(speed/LIGHT/ARCSEC, 1)
    if f is None:
        return out, failed
    use = r['clipped'] == 0; e = np.hypot(r['mu'] - r['u'], r['mv'] - r['v'])[use]; m = r['observer'][use].astype(int); a = theory.angle_arcsec(m, r['mu'][use], r['mv'][use], r['u'][use], r['v'][use])
    out['position'] = dict(count=len(e), different_stars=len(np.unique(r['star'][use])), **{f'{n}_px': round(float(x), 4) for n, x in zip(('median', 'p95', 'p99', 'max'), [*np.percentile(e, [50, 95, 99]), e.max()])}, **{f'{n}_arcsec': round(float(x), 1) for n, x in zip(('median', 'p95', 'p99'), np.percentile(a, [50, 95, 99]))})
    out['fit'] = {k: [round(x, 5) for x in v] for k, v in f.items()}; out['epoch_error_years'] = [round(x*out['years_of_motion'], 2) for x in f['motion_share']]; out['pairs'] = pairs(theory, r, table, sky); out['brightness'] = brightness(r, table, run.sensor)
    pair_limit = round(float(math.degrees(math.sqrt(2)/theory.f.min())*3600*limits['p99']), 2); out['limits'] = dict(missing_max=max(1, int(.01*count['expected'])), extra_max=None if shallow else max(1, int(.01*count['spots'])), p99_px=limits['p99'], shift_px=limits['shift'], edge_px=limits['edge'], pair_p99_arcsec=pair_limit, motion_share=0.3, brightness_slope=0.01 if run.sensor else None)
    if out['pairs']['count'] and out['pairs']['p99_arcsec'] > math.degrees(math.sqrt(2)/theory.f.min())*3600*limits['p99']:
        failed.append('stars_pairs')
    b = out['brightness']
    if run.sensor and 'slope' in b and abs(b['slope'] + .4) > max(.01, 4*b['slope_uncertainty']):
        failed.append('stars_brightness')
    saved = next((run.folder/'native/environment/apparent').rglob('directions.npz'), None) if (run.folder/'native/environment/apparent').is_dir() else None
    if saved:  # the program's own directions (Astropy), only for comparison
        with np.load(saved) as z:
            _, i, j = np.intersect1d(table['hip'], z['hip'], return_indices=True); d = np.linalg.norm(sky[i] - z['apparent_direction_gcrs'][j], axis=1)/ARCSEC
        if len(d):
            out['against_program_directions_arcsec'] = dict(stars=len(d), median=round(float(np.median(d)), 4), max=round(float(d.max()), 4))
    out['sensitivity'] = []; wrong_table = dict(table, ra=-table['ra']); axes = precession(epoch)
    for name, other, how in (('mirrored', sky, dict(mirror=True)), ('ra_sign', sky*[1, -1, 1], {}), ('rotated_0_1_deg', sky, dict(turned=True)), ('no_proper_motion', still, {}), ('equinox_of_date', sky @ axes.T, {})):
        th = theory.turned(.1) if how.pop('turned', False) else theory; q, c, _ = match(run, th, pictures, wrong_table if name == 'ra_sign' else table, other, still=None if name != 'no_proper_motion' else 2*still - sky, **how)
        moved = np.linalg.norm(other - sky, axis=1) if other is not sky else np.full(1, math.radians(.1) if name == 'rotated_0_1_deg' else math.nan); seen = np.unique(r['star'].astype(int)); moved = (moved[seen] if len(moved) > 1 else moved)*theory.f.max(); found = judge(th, q, dict(c, extra=0) if shallow else c, limits)[0]
        out['sensitivity'].append(dict(name=name, median_px=None if name in ('mirrored', 'ra_sign') else round(float(np.median(moved)), 4), max_px=None if name in ('mirrored', 'ra_sign') else round(float(moved.max()), 3), matched_share=round(1 - c['missing']/max(1, c['expected']), 3), caught=bool(set(found) - set(failed)), by=found))
    k = np.flatnonzero(use & (r['snr'] >= 20)); w = theory.size[r['observer'].astype(int)]; k = k[np.argsort(np.abs(np.hypot(r['u'][k] - w[k, 0]/2, r['v'][k] - w[k, 1]/2) - w[k, 0]/4))][:1]
    out['example'] = example(run, theory, table, sky, r, int(k[0])) if len(k) else None; return out, failed


def example(run, theory, table, sky, r, i):
    """One star with every number a pocket calculator needs."""
    m, s, t = int(r['observer'][i]), int(r['star'][i]), float(r['frame'][i]/theory.fps); q, _ = theory.camera(np.array([t]), np.array([m])); axes = theory.turn(np.repeat(q, 3, 0), np.eye(3)); d = sky[s]
    return dict(observer=run.ids[m], frame=int(r['frame'][i]), hip=int(table['hip'][s]), vmag=float(table['vmag'][s]), catalogue_ra_dec_deg=[float(table['ra'][s]), float(table['dec'][s])], ra_dec_deg=[round(math.degrees(math.atan2(d[1], d[0])) % 360, 6), round(math.degrees(math.asin(d[2])), 6)],
                axes=[[round(float(x), 7) for x in a] for a in axes], size=theory.size[m].astype(int).tolist(), fov_deg=run.scenario['observers'][m]['camera']['horizontal_fov_deg'], measured=[round(float(r['mu'][i]), 3), round(float(r['mv'][i]), 3)])
