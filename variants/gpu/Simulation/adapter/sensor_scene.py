"""Sensor mode (V2-13): one Unreal packet -> linear sensor image, target mask and per-target truth.

Unreal decides when a camera records and draws what is wide enough to have a shape, in linear light: Earth and Moon in
one image, every resolved target or observer satellite in its own tile. This module adds the unresolved targets, the
stars and the Sun as physical point sources, blends the two in the hand-over range, and exposes the detector. It is part
of the renderer: it reads true positions.

Run files (written by prepare()): native/sensor.json, native/sensor-stars.npz.
Labels: target i has label i + 1; observer satellite m has label N + m + 1 (only in tiles, never in the stored masks).
Not modelled: penumbra, atmosphere in front of stars, stray light and blooming, unresolved observer satellites,
motion blur of Earth and Moon.
"""
import json
import math
from pathlib import Path
import numpy as np
from adapter import sensor_model as model
from blocks.ideal_geometry import IdealGeometry
from blocks.trajectory_reader import TrajectoryReader
from blocks.truth_columns import truth_columns

PACKET_VERSION = 3                # 3: observer satellites have their own tiles
VERSION = 1                       # native/sensor.json and labels: bastion.sensor-image/1
EARTH_A, EARTH_B = 6378137.0, 6356752.314245   # WGS84, polar axis = world Z
MOON_M, SUN_M = 1737.4e3, 695.7e6
ATMOSPHERE_M = 100e3
MASK_SHARE = 0.2                  # mask of a target: pixels with at least this share of its brightest pixel's light
LUMINANCE = np.array([0.2126, 0.7152, 0.0722])
DTYPES = {'bodies_rgba16f': ('<f2', 4), 'tile_rgba16f': ('<f2', 4), 'tile_label_u16': ('<u2', 1)}


def star_table(catalogue_fits, kernel, epoch_utc, position_m, velocity_m_s, limit):
    """Apparent directions and V magnitudes of all catalogue stars to this magnitude, for one reference observer."""
    from adapter.astronomy import Astronomy, read_hipparcos
    rows = read_hipparcos(catalogue_fits, limit)
    if not rows:
        return np.zeros((0, 3)), np.zeros(0)
    stars = Astronomy(kernel, rows, epoch_utc).frame(0, position_m, velocity_m_s, fixed_stars=True)['stars']
    return np.array([s['apparent_direction_gcrs'] for s in stars]), np.array([r['vmag'] for r in rows])


def prepare(scenario, models, native, overrides, catalogue_fits, kernel):
    """Write the sensor files of a run and return the `sensor` block for Unreal's world.json."""
    native = Path(native); camera = scenario['observers'][0]['camera']
    if any(kind_of(o['camera']) != kind_of(camera) for o in scenario['observers']):
        raise ValueError('A rendered run needs the same camera on every observer')
    sensor = model.Sensor(camera, overrides); s = sensor.settings
    limit = s['star_limit_mag'] if s['star_limit_mag'] is not None else sensor.limiting_magnitude(1.0)
    first = scenario['observers'][0]['initial_state']
    directions, vmag = star_table(catalogue_fits, kernel, scenario['epoch_utc'], first['position_m'], first['velocity_m_s'], limit)
    np.savez_compressed(native/'sensor-stars.npz', direction=directions, vmag=vmag)
    missing = [o['instance_id'] for o in scenario['objects'] if o.get('size_m') is None or o.get('albedo') is None]
    if missing:
        raise ValueError(f'Sensor mode needs size_m and albedo of every target; missing for {len(missing)}, first {missing[0]}')
    mesh = {}
    if s['mesh_calibration'] is not None:
        table = json.loads((model.DEFAULTS_FILE.parent/s['mesh_calibration']).read_text(encoding='utf-8'))['models']
        known = {t['asset_sha256']: float(t['sphere_albedo']) for t in table.values()}  # by file: two packages share one model_id
        for name in sorted({o['model_id'] for o in scenario['objects']}):
            asset = models[name]['asset']['sha256']
            if asset not in known:
                raise ValueError(f'No brightness calibration for model {name} ({asset[:12]}); run tools/calibrate_mesh.py')
            mesh[name] = known[asset]
    info = dict(schema='bastion.sensor-image/1', settings=s, aperture_m=sensor.aperture_m, exposure_s=sensor.exposure_s,
                electrons_of_mag_0=sensor.v0_e, sky_electrons_per_pixel=sensor.sky_e, star_limit_mag=limit, stars=len(vmag),
                limiting_mag_snr5=sensor.limiting_magnitude(5.0), mesh_sphere_albedo=mesh)
    (native/'sensor.json').write_text(json.dumps(info, indent=2) + '\n', encoding='utf-8')
    widths = [float(o['size_m']) for o in scenario['objects']] + [math.hypot(*models[o['body_model_id']]['dimensions_m']) for o in scenario['observers']]
    return dict(blur_radius_px=model.REACH*sensor.sigma + 1, draw_from_px=s['hand_over_px'][0], earth_radius_m=EARTH_A + ATMOSPHERE_M,
                moon_radius_m=MOON_M, diameters_m=widths)


def check_prepared(native, wanted, camera=None):
    """A prepared world folder must hold exactly the sensor mode that the run configuration asks for."""
    native = Path(native); on = bool((wanted or {}).get('enabled')); block = 'sensor' in json.loads((native/'world.json').read_text(encoding='utf-8'))
    if not on:
        if block:
            raise ValueError('The prepared world was made for sensor mode; run it with the same sensor settings, or prepare it again without them')
        return
    if not block or not (native/'sensor.json').is_file() or not (native/'sensor-stars.npz').is_file():
        raise ValueError('Sensor mode is on, but the prepared world has no sensor data (world.json "sensor", sensor.json, sensor-stars.npz); '
                         'take a world prepared with this configuration, or start from the scenario without --prepared')
    stored = json.loads((native/'sensor.json').read_text(encoding='utf-8'))['settings']; asked = model.settings({**model.profile_settings(camera or {}), **wanted})
    changed = sorted(k for k in set(stored) | set(asked) if stored.get(k) != asked.get(k))
    if changed:
        raise ValueError(f'The prepared world was made with other sensor settings: {changed}')


def blocked(start, end, moon=None, infinite=False):
    """True where the segment start -> end (or the ray along end) meets the Earth ellipsoid or the Moon."""
    def sphere(a, d, radius):
        t = -(d @ a)/np.maximum((d*d).sum(1), 1e-300); t = np.maximum(t, 0) if infinite else np.clip(t, 0, 1)
        return ((a + t[:, None]*d)**2).sum(1) < radius*radius
    end = np.atleast_2d(end); d = end if infinite else end - start; stretch = np.array([1.0, 1.0, EARTH_A/EARTH_B])
    hit = sphere(start*stretch, d*stretch, EARTH_A)
    return hit | sphere(start - moon, d, MOON_M) if moon is not None else hit


def read_planes(meta, data):
    """Image planes of a version 2 packet, in the order of the metadata."""
    at, out = 0, []
    for p in meta['planes']:
        dtype, channels = DTYPES[p['kind']]; n = p['width']*p['height']*channels
        a = np.frombuffer(data, dtype=dtype, count=n, offset=at); at += a.nbytes
        out.append((p, a.reshape(p['height'], p['width'], channels) if channels > 1 else a.reshape(p['height'], p['width'])))
    if at != len(data):
        raise ValueError('Incomplete native sensor packet')
    return out


def kind_of(camera):
    """What makes two cameras take the same picture from the same place; not where they point."""
    return {k: v for k, v in camera.items() if k not in ('body_from_camera', 'pointing', 'exposure_ev100', 'limiting_mag', 'sun_exclusion_deg')}


class SensorScene:
    """Images of one kind of camera: that of `observer`. Others in the world are drawn as satellites; their images need a scene of their own."""

    def __init__(self, scenario, trajectory, info, stars, vmag, single_frame=False, observer=0):
        self.s = scenario; self.reader = TrajectoryReader(trajectory); self.geo = IdealGeometry(scenario, self.reader); self.info = info
        camera = scenario['observers'][observer]['camera']; self.fps = self.geo.rates[observer].item()
        self.mine = {k for k, o in enumerate(scenario['observers']) if kind_of(o['camera']) == kind_of(camera)}
        self.sensor = model.Sensor(camera, info['settings'], single_frame); self.half = self.sensor.exposure_s/2
        self.stars = np.asarray(stars, dtype=float).reshape(-1, 3); self.star_e = self.sensor.electrons(vmag)
        # Mean mesh brightness becomes that of the sphere with the scenario's albedo; without a table the mesh is used as it is.
        self.mesh_gain = [o['albedo']/info['mesh_sphere_albedo'][o['model_id']] if info['mesh_sphere_albedo'] else 1.0 for o in scenario['objects']]
        self.count = self.geo.N + self.geo.M + 2

    @classmethod
    def load(cls, native, scenario):
        native = Path(native)
        with np.load(native/'sensor-stars.npz') as z:
            stars, vmag = z['direction'], z['vmag']
        return cls(scenario, native/'trajectory.bin', json.loads((native/'sensor.json').read_text(encoding='utf-8')), stars, vmag)

    def project(self, d, r):
        c = d @ r; z = c[:, 2]; safe = np.where(z > 1e-9, z, np.nan)
        return self.sensor.f*c[:, 0]/safe + self.sensor.width/2, self.sensor.f*c[:, 1]/safe + self.sensor.height/2, z

    def light(self, observer, frame, planes=()):
        """Noise-free electrons per pixel, and one record per target near the image. frame: may be a fraction, for other moments than the frame times."""
        if observer not in self.mine:
            raise ValueError(f'camera {observer} is of another kind than this scene')
        q = self.sensor; g = self.geo; t = frame/self.fps; shape = (q.height, q.width); half = self.half
        p, vel = self.reader.sample(np.full(self.count, t), np.arange(self.count)); me = g.N + observer
        pose = []
        for dt in (-half, 0.0, half):
            r, off = g.cams.pose(np.array([t + dt]), np.array([observer])); pose.append((r[0], p[me] + vel[me]*dt + off[0], dt))
        r, centre, _ = pose[1]; moon, sun = p[g.sun + 1], p[g.sun]
        entity = p[:g.N + g.M]; away = np.linalg.norm(entity - centre, axis=1); shift = [self.project(entity + vel[:g.N + g.M]*dt - c, a) for a, c, dt in pose]
        moved = [np.nan_to_num(shift[2][i] - shift[0][i]) for i in (0, 1)]
        image = np.zeros(shape); covered = np.zeros(shape); tiles = {}; bodies = None

        for info, a in planes:
            if info['kind'] == 'bodies_rgba16f':
                bodies = a
            elif info['kind'] == 'tile_rgba16f':
                tiles[info['label']] = [info, a]
            else:
                tiles[info['label']].append(a == info['label']); tiles[info['label']][0]['front'] = a  # label of the nearest object at every sample
        for info, a, own in tiles.values():
            n = info['width']; step = info['size']/n; ys, xs = np.nonzero(own)
            py = np.floor(info['y0'] + (ys + .5)*step).astype(int); px = np.floor(info['x0'] + (xs + .5)*step).astype(int)
            ok = (py >= 0) & (py < q.height) & (px >= 0) & (px < q.width)
            part = np.bincount(py[ok]*q.width + px[ok], minlength=image.size).reshape(shape)*step*step
            covered = np.maximum(covered, part); info['covered'] = part >= 0.5

        if bodies is not None:  # Earth and Moon, one linear sample per pixel, behind the resolved objects
            y, x = np.ogrid[:q.height, :q.width]; x = (x + .5 - q.width/2)/q.f; y = (y + .5 - q.height/2)/q.f
            ratio = np.maximum(bodies[..., :3].astype(np.float64) @ LUMINANCE, 0)/self.sun_intensity
            image += model.blur(q.surface_electrons(ratio, x, y)*(1 - np.minimum(covered, 1)), q.sigma)

        # stars and the Sun, behind everything
        edge = model.REACH*q.sigma + 2; wide = math.hypot(q.width/2 + edge, q.height/2 + edge)/q.f
        k = np.flatnonzero(self.stars @ r[:, 2] > (1 - 1e-9)/math.sqrt(1 + wide*wide)); u, v, z = self.project(self.stars[k], r)  # first the circle around the image
        inside = (z > 0) & (u > -edge) & (u < q.width + edge) & (v > -edge) & (v < q.height + edge); inside[inside] = ~blocked(centre, self.stars[k[inside]], moon, infinite=True)
        k, u, v = k[inside], u[inside], v[inside]; (u0, v0, _), (u1, v1, _) = (self.project(self.stars[k], pose[i][0]) for i in (0, 2))
        e = self.star_e[k]*(1 - covered[np.clip(v.astype(int), 0, q.height - 1), np.clip(u.astype(int), 0, q.width - 1)])
        model.add_points(image, u, v, e, q.sigma, u1 - u0, v1 - v0)
        d = (sun - centre)[None]; u, v, z = self.project(d, r); size = 2*SUN_M/np.linalg.norm(d)*q.f
        if z[0] > 0 and not blocked(centre, d, moon, infinite=True)[0]:
            self._add(image, model.source_patch(shape, u[0], v[0], q.sun_e, q.sigma, (0, 0), size, (0, 0, -1.0)))

        # resolved observer satellites, as rendered: nothing says how bright they should be
        for label, tile in tiles.items():
            if label > g.N:
                self._add(image, self._tile_light(tile, (moved[0][label - 1], moved[1][label - 1]), 1.0))

        # targets
        target = p[:g.N]; distance = away[:g.N]; width = g.size_m/distance*q.f; u, v, z = (a[:g.N] for a in shift[1])
        reach = edge + width; near = np.flatnonzero((z > 0) & (u > -reach) & (u < q.width + reach) & (v > -reach) & (v < q.height + reach))
        records = []
        if len(near):
            true = truth_columns(np.broadcast_to(centre, (len(near), 3)), np.broadcast_to(vel[me], (len(near), 3)), target[near], vel[near],
                                 np.broadcast_to(sun, (len(near), 3)), g.size_m[near], g.albedo[near], g.earth_albedo)
            hidden = blocked(centre, target[near], moon)
            for j, n in enumerate(near):
                label = int(n) + 1; mag = float(true['apparent_mag'][j]); e = float(q.electrons(mag)); tile = tiles.get(label)
                streak = (float(moved[0][n]), float(moved[1][n]))
                share = model.hand_over(width[n], self.info['settings']['hand_over_px']) if tile else 0.0; parts = []
                if share < 1 and not hidden[j]:
                    x, y = (min(q.width - 1, max(0, int(u[n]))), min(q.height - 1, max(0, int(v[n]))))
                    front = any(away[m - 1] < distance[n] for m in tiles if m != label and tiles[m][0]['covered'][y, x])
                    if not front:
                        toward = r.T @ ((sun - target[n])/np.linalg.norm(sun - target[n]))
                        parts.append(model.source_patch(shape, u[n], v[n], (1 - share)*e, q.sigma, streak, width[n], toward))
                if share > 0 and e > 0:
                    parts.append(self._tile_light(tile, streak, share*self.mesh_gain[n]))
                    if g.earth_albedo is not None:  # Unreal lights the mesh by the Sun only, so the Earth's light is a separate part
                        extra = share*(e - float(q.electrons(true['direct_mag'][j])))*self._open_share(tile, u[n], v[n], width[n], distance[n], away, centre, r, moon)
                        parts.append(self._tile_even(tile, streak, extra))
                parts = [part for part in parts if part is not None]; total = sum(float(part[0].sum()) for part in parts)
                for part in parts:
                    self._add(image, part)
                records.append(dict(label=label, instance_id=int(g.ids[n]), u=float(u[n]), v=float(v[n]), mag=mag if math.isfinite(mag) else None,
                                    electrons=total, diameter_px=float(width[n]), mesh_share=float(share), streak_px=float(math.hypot(*streak)),
                                    range_m=float(distance[n]), parts=parts, covered=tile[0]['covered'] if tile and share > 0.5 else None))
        self.hidden_by = [(float(away[label - 1]), tile[0]['covered']) for label, tile in tiles.items() if label > g.N]
        return image, records

    def _tile_light(self, tile, streak, gain):
        q = self.sensor; info, a, own = tile; step = info['size']/info['width']; ys, xs = np.nonzero(own); radiance = np.zeros(own.shape)
        tx = (info['x0'] + (xs + .5)*step - q.width/2)/q.f; ty = (info['y0'] + (ys + .5)*step - q.height/2)/q.f
        ratio = np.maximum(a[ys, xs, :3].astype(np.float64) @ LUMINANCE, 0)/self.sun_intensity
        radiance[ys, xs] = q.surface_electrons(ratio, tx, ty)*step*step*gain
        return model.tile_patch((q.height, q.width), radiance, info['x0'], info['y0'], step, q.sigma, streak)

    def _tile_even(self, tile, streak, electrons):
        """This much light, spread evenly over the part of the object that is in view."""
        q = self.sensor; info, _, own = tile; count = int(own.sum())
        return model.tile_patch((q.height, q.width), own*(electrons/count), info['x0'], info['y0'], info['size']/info['width'], q.sigma, streak) if count and electrons > 0 else None

    def _open_share(self, tile, u, v, width, distance, away, centre, r, moon, n=64):
        """Share of the disc around a target that nothing nearer covers and that lies inside its tile (a tile larger than the
        image ends at the image border). The mesh is taken to fill the disc evenly: its hidden shape is not in the packet."""
        q = self.sensor; info = tile[0]; a = (np.arange(n) + .5)*2/n - 1; x, y = np.meshgrid(a, a); k = x*x + y*y < 1; x, y = u + x[k]*width/2, v + y[k]*width/2
        step = info['size']/info['width']; col, row = np.floor((x - info['x0'])/step).astype(int), np.floor((y - info['y0'])/step).astype(int)
        inside = (col >= 0) & (col < info['width']) & (row >= 0) & (row < info['height']); front = np.zeros(len(x), int); front[inside] = info['front'][row[inside], col[inside]]
        nearer = np.append(np.inf, away)[np.where(front <= len(away), front, 0)] < distance
        ray = np.stack([(x - q.width/2)/q.f, (y - q.height/2)/q.f, np.ones(len(x))], 1) @ r.T; ray *= distance/np.linalg.norm(ray, axis=1)[:, None]
        return float((inside & ~((front != info['label']) & nearer) & ~blocked(centre, centre + ray, moon)).mean())

    hidden_by = ()  # (distance, covered pixels) of the resolved observer satellites of the last image
    sun_intensity = 5.0  # of the last packet; the renderer's light setting, divided out again

    @staticmethod
    def _add(image, part):
        if part is not None:
            a, y, x = part; image[y:y + a.shape[0], x:x + a.shape[1]] += a

    def masks(self, records):
        """(mask, auxiliary mask). A visible target owns the pixels where its light is strong or its body is; the nearest wins.
        The auxiliary mask marks targets inside the image whether or not they can be seen."""
        q = self.sensor; mask = np.zeros((q.height, q.width), np.uint16); aux = mask.copy()
        for t in sorted([*records, *(dict(range_m=r, hides=c) for r, c in self.hidden_by)], key=lambda t: -t['range_m']):
            if 'hides' in t:
                mask[t['hides']] = 0
                continue
            own = np.zeros(mask.shape, bool)
            if t['electrons'] > self.info['settings']['min_target_electrons']:
                light = np.zeros(mask.shape) if len(t['parts']) > 1 else None
                for a, y, x in t['parts']:
                    if light is None:
                        own[y:y + a.shape[0], x:x + a.shape[1]] = a >= MASK_SHARE*a.max()
                    else:
                        light[y:y + a.shape[0], x:x + a.shape[1]] += a
                if light is not None:
                    own = light >= MASK_SHARE*light.max()
                if t['covered'] is not None:
                    own |= t['covered']
            mask[own] = t['label']; aux[own] = t['label']
            if 0 <= t['u'] < q.width and 0 <= t['v'] < q.height:
                aux[int(t['v']), int(t['u'])] = t['label']
        return mask, aux

    def compose(self, meta, planes):
        """Everything the consumer stores for one packet."""
        observer = meta['observer_index'] - self.geo.N; self.sun_intensity = float(meta['sun_intensity']); frame = meta['world_frame_index']
        light, records = self.light(observer, frame, planes); mask, aux = self.masks(records)
        electrons = self.sensor.expose(light, (observer, frame)); rows = []; labels = {}
        for t in records:
            own = mask == t['label']; pixels = int(own.sum()); held = int((aux == t['label']).sum())
            if not held:
                continue
            total = mu = mv = 0.0
            for a, y, x in t['parts']:
                total += a.sum(); mu += (a.sum(0) @ (np.arange(a.shape[1]) + x + .5)); mv += (a.sum(1) @ (np.arange(a.shape[0]) + y + .5))
            ys, xs = np.nonzero(own); seen = pixels > 0
            rows.append(dict(target=t['label'], u=float(mu/total) if seen else math.nan, v=float(mv/total) if seen else math.nan, pixels=pixels, aux_pixels=held,
                             brightness=float(total) if seen else 0.0, bbox=[int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1] if seen else [-1]*4))
            labels[t['label']] = dict(centre_uv=[t['u'], t['v']], expected_electrons=t['electrons'], apparent_mag=t['mag'], diameter_px=t['diameter_px'],
                                      streak_px=t['streak_px'], mesh_share=t['mesh_share'], state='unresolved' if t['mesh_share'] == 0 else 'resolved' if t['mesh_share'] == 1 else 'hand_over')
        rows.sort(key=lambda x: x['target'])
        return dict(counts=self.sensor.counts(electrons), mask=mask, aux=aux, rows=rows, labels=labels, light=light, records=records)

    def preview(self, counts):
        """8-bit grey picture for people: background removed and brightened. Not for measurement."""
        s = self.info['settings']; noise = math.sqrt(self.sensor.read_e**2 + self.sensor.sky_e) if s['noise'] else 0.5
        e = (counts.astype(np.float32) - s['pedestal_counts'])*self.sensor.gain - (self.sensor.sky_e if s['noise'] else 0)
        x = np.maximum(e - 3*noise, 0); top = max(self.sensor.gain*(self.sensor.top - s['pedestal_counts']), 1.0)
        return np.rint(255*np.minimum(1, np.arcsinh(x/(5*noise))/math.asinh(top/(5*noise)))).astype(np.uint8)
