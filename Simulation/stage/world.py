"""The input of a run. The rest of the stage demo only uses the methods of IdealWorld.

IdealWorld: the simulator's ideal measurements plus random angle errors. ImageWorld: the spots that M1 found in images
(tools/run_image_chain.py); the page then draws the tracklets that M2 makes of them. The phone gets the images themselves and runs M1
when tools/make_phone_images.py has stored them for its cameras; otherwise it gets the spots.
Reads neither the truth files nor the target columns of the trajectory; score_arguments() only passes their place on.
"""
import io
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from adapter.provenance import sha256_file
from blocks.ideal_geometry import Cameras, camera_rates
from od import data, detections, ideal, m2, orbit
from tools import run_od

LINK_GAP, LINK_PX = 10, 40      # display only: same spot if at most so many frames and pixels per frame apart
VIEW_STEP = 6                   # every sixth frame is enough to draw
GLOBE_STEP_S = 30.0
IMAGES_SCHEMA = 'bastion.phone-images/2'
TRIED = 3                       # with images: M2 runs for so many cameras before one is chosen; for all 50 of a full world it takes over a minute


class IdealWorld:
    false_per_sr = None         # false alarms M2 must expect, per image and steradian; None: every spot is a target
    notes = dict(boxNote='框線取自模擬的正確位置，不是演算法偵測結果', rayNote='橘線：視線，取自模擬的正確位置', playNote='畫面是模擬位置的回放；計算同時在背景進行')

    def __init__(self, folder, noise_arcsec, seed, from_hour, to_hour):
        folder = Path(folder).resolve()
        self.measurements, self.scenario, self.trajectory = folder / 'measurements' / 'ideal', folder / 'scenario.json', folder / 'native' / 'trajectory.bin'
        for path in (self.scenario, self.trajectory):
            if not path.is_file():
                raise FileNotFoundError(f'世界資料夾缺少檔案：{path}')
        if not any(self.measurements.glob('l1-*.npz')):
            raise FileNotFoundError(f'世界資料夾缺少量測檔：{self.measurements / "l1-*.npz"}')
        if not 0 <= from_hour < to_hour:
            raise ValueError('結束時間必須晚於開始時間')
        self.noise, self.seed, self.hours = noise_arcsec, seed, (from_hour, to_hour)
        scenario = json.loads(self.scenario.read_text(encoding='utf-8'))
        self.rates, self.epoch = camera_rates(scenario).astype(float), scenario['epoch_utc']
        self.n_objects, self.n_observers = len(scenario['objects']), len(scenario['observers'])
        self.sizes = [(x['camera']['width'], x['camera']['height']) for x in scenario['observers']]
        self.label = f'輸入：理想量測，加上每軸 {noise_arcsec:g} 角秒的隨機誤差（還不是影像）'

    def _source(self):
        return dict(measurements=self.measurements, noise_arcsec=self.noise, seed=self.seed, from_hour=self.hours[0], to_hour=self.hours[1])

    def od_arguments(self):
        return ['--measurements', self.measurements, '--scenario', self.scenario, '--trajectory', self.trajectory, '--noise-arcsec', self.noise,
                '--seed', self.seed, '--from-hour', self.hours[0], '--to-hour', self.hours[1]]

    def same_input(self, provenance):
        """Whether the tracks file with this provenance was made from the same scenario and the same angle errors."""
        return self._read_by(provenance, self.scenario) and provenance['seed'] == self.seed and provenance['settings'] == dict(
            noise_arcsec=self.noise, window_s=[h * 3600.0 for h in self.hours])

    def _read_by(self, provenance, *files):
        return {sha256_file(p) for p in files} <= {x['sha256'] for x in data.world_inputs(provenance)}

    def score_arguments(self):
        return ['--truth', self.measurements, '--scenario', self.scenario, '--trajectory', self.trajectory]

    def phone_input(self, chosen):
        """(job fields, payload, observer states) for these observers. The payload is all the phone gets."""
        z, observers, rate, provenance = run_od.load_measurements(SimpleNamespace(
            scenario=self.scenario, trajectory=self.trajectory, observers=chosen, **self._source()))
        spots, known, images, buffer = dict(t=z.t, observer=z.observer, u=z.u, sigma=z.sigma), {}, None, io.BytesIO()
        if file := self.phone_images(chosen):       # what M1 needs beside the images: optics [cameras][9], star_direction [stars][3], star_counts [cameras][stars]
            with np.load(file.with_name('known.npz')) as x:
                known, images = {k: x[k] for k in ('optics', 'star_direction', 'star_counts')}, json.loads(str(x['meta']))['images']
            spots = {k: v[:0] for k, v in spots.items()}
        np.savez(buffer, **spots, step=observers.step, states=observers.states[:, chosen], satellite=observers.satellite[chosen], **known)
        rates, density = (x if x is None else np.broadcast_to(x, self.n_observers)[chosen].tolist() for x in (rate, self.false_per_sr))
        return dict(observers=chosen, rates_hz=rates, false_per_sr=density, images=images, provenance=provenance), buffer.getvalue(), observers

    def phone_images(self, chosen):
        """The file of images for exactly these observers, or None: then the phone gets spots."""
        return None

    def _detections(self):
        parts = []
        for path in ideal.measurement_files(self.measurements):
            with np.load(path) as z:
                first, end = (h * 3600 * self.rates[z['observer']] for h in self.hours)
                keep = (z['frame'] >= first) & (z['frame'] < end)
                parts.append([z[k][keep] for k in ('frame', 'observer', 'u_px', 'v_px', 'ra_rad', 'dec_rad')])
        return list(map(np.concatenate, zip(*parts)))

    def busiest(self):
        """The observer to show when none is given: most sightings of 3 to 60 s, then the lowest number."""
        return _most_short(self._sightings(range(self.n_observers)))

    def _sightings(self, chosen):
        """What the page draws: for each of these observers a list of (seconds, u px, v px, direction), one for each spot that moves through its camera."""
        columns, found = self._detections(), {}
        for k in chosen:
            frame, _, u, v, ra, dec = (x[columns[1] == k] for x in columns)
            w, found[k] = orbit.direction(ra, dec), []
            for rows in _spots(frame, u, v):
                keep = [i for n, i in enumerate(rows) if n % VIEW_STEP == 0 or i == rows[-1]]
                found[k].append((frame[keep] / self.rates[k], u[keep], v[keep], w[keep]))
        return found

    def view(self, shown, phone):
        """Drawing data: spots in the camera of one observer, and the observers around the Earth (km)."""
        spots = [[[round(float(t), 3), round(float(x), 1), round(float(y), 1), *(round(float(c), 4) for c in w)] for t, x, y, w in zip(*s)] for s in self._sightings([shown])[shown]]
        t = self.globe_times()
        states = ideal.read_observers(self.trajectory, self.n_objects, self.n_observers, t[-1])
        rows = [states.at(np.full(self.n_observers, x), np.arange(self.n_observers))[0] / 1000 for x in t]
        return dict(epoch=self.epoch, start=t[0], end=t[-1], step=GLOBE_STEP_S, width=self.sizes[shown][0], height=self.sizes[shown][1], shown=shown, phone=phone,
                    spots=sorted(spots), observers=np.round(rows).astype(int).tolist())

    def globe_times(self):
        first, end = (h * 3600.0 for h in self.hours)
        return np.minimum(first + GLOBE_STEP_S * np.arange(int(np.ceil((end - first) / GLOBE_STEP_S)) + 1), end).tolist()



class ImageWorld(IdealWorld):
    """The same world, seen through M1. detections: <run_image_chain output>/<noise>/detections.npz; it sets the time window."""
    notes = dict(boxNote='框線：M1 在影像裡找到、M2 連成短軌跡的光點', rayNote='橘線：視線，取自 M1 找到的光點', playNote='畫面是偵測結果的回放；計算同時在背景進行')

    def __init__(self, folder, detections_file):
        self.detections = Path(detections_file).resolve()
        _, meta = detections.read(self.detections)
        super().__init__(folder, 0.0, meta['noise_seed'], *(s / 3600 for s in meta['window_s']))
        self.false_per_sr = run_od.false_alarm_density(self.scenario)
        self._found, self.rate_hz = {}, meta['rate_hz']
        self.label = (f'輸入：M1 事先從模擬影像找到的光點（口徑 {1000 * meta["aperture_m"]:g} mm，{"含雜訊" if meta["noise"] == "noisy" else "無雜訊"}，'
                      f'每秒 {meta["rate_hz"]:g} 張）' + ('；影像只在目標經過前後產生' if meta['frame_plan']['coverage'] == 'events' else ''))

    def _source(self):
        return dict(detections=self.detections)

    def same_input(self, provenance):
        return self._read_by(provenance, self.scenario, self.detections)

    def phone_images(self, chosen):
        folder = self.detections.parent / images_folder(chosen)
        if not (folder / 'known.npz').is_file():        # written last: no images, or not all of them
            return None
        with np.load(folder / 'known.npz') as known:
            meta = json.loads(str(known['meta']))
        if meta['schema'] != IMAGES_SCHEMA or meta['detections_sha256'] != sha256_file(self.detections):
            raise ValueError(f'{folder} was made for other detections; make it again with tools/make_phone_images.py')
        images = folder / 'images.bin'
        if not images.is_file() or images.stat().st_size != meta['bytes']:
            raise ValueError(f'{images} is not complete; make it again with tools/make_phone_images.py')
        return images

    def busiest(self):
        """The same rule on what M1 found: among the cameras with most spots. False alarms are equally frequent in all cameras."""
        z, _ = detections.read(self.detections)
        count = np.bincount(z.observer, minlength=self.n_observers)
        order, tried = np.argsort(-count, kind='stable').tolist(), {}
        for k in order:
            if len(tried) >= TRIED and any(tried.values()) or not count[k]:
                break
            tried.update(self._sightings([k]))
        return _most_short(tried or {0: []})

    def _sightings(self, chosen):
        missing = [k for k in chosen if k not in self._found]
        if missing:
            self._found.update(self._track(missing))
        return {k: self._found[k] for k in chosen}

    def _track(self, chosen):
        z, observers, rate, _ = run_od.load_measurements(SimpleNamespace(scenario=self.scenario, trajectory=self.trajectory, observers=list(chosen), **self._source()))
        tracklets, _ = m2.link(z, observers, rate, false_per_sr=self.false_per_sr)
        cameras, found = Cameras(json.loads(self.scenario.read_text(encoding='utf-8'))['observers']), {k: [] for k in chosen}
        for x in tracklets:
            k = x.observer
            right, down, depth = np.einsum('nji,nj->ni', cameras.pose(x.t, np.full(len(x.t), k))[0], x.u).T
            found[k].append((x.t, cameras.focal[k] * right / depth + cameras.widths[k] / 2, cameras.focal[k] * down / depth + cameras.heights[k] / 2, x.u))
        return found

    def od_arguments(self):
        return ['--detections', self.detections, '--scenario', self.scenario, '--trajectory', self.trajectory]


def images_folder(observers):
    return 'phone-' + '-'.join(map(str, sorted(observers)))


def _most_short(found):
    """The camera with most sightings of 3 to 60 s, then with any at all, then the lowest number."""
    return max(found, key=lambda k: (sum(3 <= t[-1] - t[0] <= 60 for t, *_ in found[k]), len(found[k]) > 0, -k))


def _spots(frame, u, v):
    """Rows of each spot moving through one camera, by nearest position in the next frames. For drawing the ideal world; M2 does not use it."""
    done, live = [], []
    for f in np.unique(frame):
        rows = np.flatnonzero(frame == f).tolist()
        done += [x for x in live if f - frame[x[-1]] > LINK_GAP]
        live = [x for x in live if f - frame[x[-1]] <= LINK_GAP]
        pairs = sorted((float(np.hypot(u[i] - u[x[-1]], v[i] - v[x[-1]])), k, i) for k, x in enumerate(live) for i in rows)
        used, taken = set(), set()
        for d, k, i in pairs:
            if k not in used and i not in taken and d <= LINK_PX * (f - frame[live[k][-1]]):
                live[k].append(i)
                used.add(k)
                taken.add(i)
        live += [[i] for i in rows if i not in taken]
    return done + live
