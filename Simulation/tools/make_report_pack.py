"""A small folder of things to show from one finished world: marked images, one clip, orbits, charts, numbers, index.md (Traditional Chinese).

    python -B Simulation/tools/make_report_pack.py --world <designed world> --chain <output of run_image_chain.py> --stars <star cache> --output <new folder>
        [--noise clean|noisy] [--result od] [--score <score.json>] [--seed 0] [--no-clip] [--setup-cache <folder with ffmpeg>] [--release <record>]

The chain keeps no pictures, only spots. This makes the few chosen images again with the functions of the chain itself (tools/image_spots.py) and compares the
spots of every image with the stored ones; when they differ it stops, because the pictures would not be those of the result.
The images are chosen by RULES below and a fixed seed, never by looks; cases that went wrong are always included when there are any.
Charts and tables of scored worlds alone, one HTML file, without opening any world:

    python -B Simulation/tools/make_report_pack.py --from-scores <seed>=<score.json> [...] --noise clean|noisy --source "<where from>" --output <new .html>

Nothing here feeds back into a method. About a minute for one world, one process. Needs a Chinese font (Windows has one). The seeds of the acceptance and show worlds need --release.
"""
import argparse
import base64
import csv
import hashlib
import html
import json
import math
from pathlib import Path
import sys
import tempfile
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from adapter import sensor_scene, streaks  # noqa: E402
from adapter.provenance import git_state, progress, sha256_file  # noqa: E402
from blocks.ideal_geometry import Cameras  # noqa: E402
from blocks.trajectory_reader import TrajectoryReader  # noqa: E402
from od import data, detections, m1, orbit, scoring, star_removal  # noqa: E402
from replay import video  # noqa: E402
from tools import image_spots, make_phone_images, report_pack_drawing as drawing, run_image_chain as chain, score_image_chain, score_m1_sensor, score_od  # noqa: E402

SCHEMA = 'bastion.report-pack/1'
BRIGHT_MAG = 6.0                # 07 section 3: bright enough to count on
SHARE = 0.05                    # 'bright' and 'faint': this share of all sightings at either end
STAR_MAG, STAR_PX = 3.0, 40.0   # 'near a bright star'
CLIP_IMAGES, CLIP_FPS = 180, 10     # at most 18 s; the encoder gives 4 Mbit/s, so at most about 9 MB
CLIP_LEAST_S = 10.0             # shorter passes are not worth a clip; 07 section 3 calls 10 s a long pass
SAME_SPOT_RAD = 1e-9            # a stored spot and the same one made again (another processor may round differently)
PARAMETERS = dict(pos_err_m=('位置', '公尺'), vel_err_m_s=('速度', '公尺／秒'), sma_err_m=('半長軸', '公尺'), ecc_err=('離心率', ''), inc_err_deg=('傾角', '度'),
                  raan_err_deg=('升交點赤經', '度'), arg_lat_err_deg=('緯度幅角', '度'), pos_3h_err_m=('3 小時後的位置', '公尺'))
# name of the file, title, the rule in words. One sighting = one target in one image. Drawn with numpy.random.default_rng([seed, number of the rule]).
RULES = [
    ('bright', '明亮的目標', f'從最亮的 {SHARE:.0%} 目標影像中抽一張'),
    ('faint', '很暗的目標', f'從最暗的 {SHARE:.0%} 目標影像中抽一張（只算沒有比相機極限更暗的）'),
    ('near-star', '目標靠近亮星', f'從離亮星（V {STAR_MAG:g} 或更亮）不到 {STAR_PX:g} 像素的目標影像中抽一張'),
    ('two-targets', '同時有兩個目標', '從同時有兩個以上目標的影像中抽一張'),
    ('streak', '拖得最長的目標', '曝光時移動最長的那一張（不是抽的）'),
    ('moon', '月球在附近', '從月球在畫面內、又有目標的影像中抽一張'),
    ('missed', '失敗：漏掉目標', f'從亮於 V {BRIGHT_MAG:g} 卻沒找到的目標影像中抽一張；沒有的話，從極限以內沒找到的抽'),
    ('false-alarm', '失敗：假警報', '從「那裡沒有目標卻有光點」的影像中抽一張'),
    ('failed-orbit', '失敗：軌道沒找到或不合格的物體', '從這些物體的目標影像中抽一張'),
    ('empty', '沒有目標的天空', '從特意留的無目標片段中抽一張'),
]


class Result:
    """What the chain and the scoring left, and every sighting of the planned images."""

    def __init__(self, a):
        score_m1_sensor.seed_of(a.world, a.release)      # before anything of the world is read
        self.world, self.noise = a.world, a.noise
        self.chain = json.loads((a.chain / 'chain.json').read_text(encoding='utf-8')); self.settings = s = self.chain['settings']; score_image_chain.check_world(s, a.world)
        if a.noise not in s['sensors']:
            raise ValueError(f'the chain has no {a.noise} images, only {", ".join(s["sensors"])}')
        self.scenario = json.loads((a.world / 'scenario.json').read_text(encoding='utf-8')); self.fps, self.every = s['fps'], s['frame_plan']['every']
        od = a.chain / a.noise / a.result; self.score = json.loads((a.score or od / 'score.json').read_text(encoding='utf-8'))
        self.catalogue = data.read_catalogue(od / 'catalogue.json'); self.spots, self.meta = detections.read(a.chain / a.noise / 'detections.npz')
        used = {x['file']: x['sha256'] for x in self.catalogue['provenance']['inputs']}
        if used.get('detections.npz') != sha256_file(a.chain / a.noise / 'detections.npz'):
            raise ValueError(f'{od / "catalogue.json"} was not made from the spots of this chain')
        scored = {x['file']: x['sha256'] for x in self.score['provenance']['inputs']}; self.same_score = scored['catalogue.json'] == sha256_file(od / 'catalogue.json')
        if not self.same_score:
            raise ValueError('score.json belongs to another catalogue.json; score again with tools/score_od.py')
        self.truth = scoring.Truth(a.world / 'measurements/ideal', a.world / 'scenario.json', a.world / 'native/trajectory.bin'); self._sightings(a)

    def _sightings(self, a):
        folder = a.world / 'measurements/ideal'; t = self.truth; self.plan = make_phone_images.plan_of(self.settings, self.scenario, a.world); key = lambda o, f: np.asarray(o, np.int64) * 10**8 + f  # noqa: E731
        planned = np.isin(key(t.observer, t.frame), key(self.plan[:, 0], self.plan[:, 1])); column = lambda kind, name: np.concatenate([score_image_chain._column(p, name) for p in sorted(folder.glob(f'{kind}-*.npz'))])[planned]  # noqa: E731
        self.o, self.f, self.i, self.u, self.counts = (x[planned] for x in (t.observer, t.frame, t.instance, t.u, t.counts)); self.mag = column('truth', 'apparent_mag'); self.xy = np.stack([column('l1', 'u_px'), column('l1', 'v_px')], 1).astype(float)
        self.key = key(self.o, self.f); s = self.spots; spot_key = key(s.observer, np.rint(s.t * self.fps).astype(np.int64)); order = np.argsort(self.key, kind='stable'); lo, hi = (np.searchsorted(self.key[order], spot_key, side) for side in ('left', 'right'))
        n = hi - lo; k = np.repeat(np.arange(len(n)), n); row = order[np.arange(len(k)) - np.repeat(np.cumsum(n) - n, n) + np.repeat(lo, n)]
        focal = self.scenario['observers'][int(self.plan[0, 0])]['camera']; self.focal = focal['width'] / 2 / math.tan(math.radians(focal['horizontal_fov_deg'] / 2)); near = np.linalg.norm(s.u[k] - self.u[row], axis=1) < score_m1_sensor.MATCH_PX / self.focal
        self.hit = np.zeros(len(self.f), bool); self.hit[row[near]] = True; real = np.zeros(len(n), bool); real[k[near]] = True
        real[~real] = self._fainter(np.flatnonzero(~real))
        self.false = np.stack([s.observer[~real], np.rint(s.t[~real] * self.fps).astype(np.int64)], 1); self.spot_key = spot_key

    def _fainter(self, k):
        """Which of these spots lie on a target that the ideal measurements leave out, because it is too faint. Such a spot is no false alarm."""
        reader = TrajectoryReader(self.world / 'native/trajectory.bin'); cams = Cameras(self.scenario['observers']); n = len(self.scenario['objects']); out = np.zeros(len(k), bool)
        for a in range(0, len(k), 5000):
            j = k[a:a + 5000]; t, o = self.spots.t[j], self.spots.observer[j]; me = reader.sample(t, n + o)[0] + cams.pose(t, o)[1]; d = reader.sample(t[:, None], np.arange(n)[None])[0] - me[:, None]; d /= np.linalg.norm(d, axis=2)[..., None]
            out[a:a + 5000] = (np.linalg.norm(d - self.spots.u[j][:, None], axis=2) < score_m1_sensor.MATCH_PX / self.focal).any(1)
        reader.close(); return out

    def stored(self, observer, frame):
        return self.spots.u[self.spot_key == observer * 10**8 + frame]


def moon_in_field(r, observer, frame):
    """Whether the centre of the Moon is inside these images."""
    reader = TrajectoryReader(r.world / 'native/trajectory.bin'); cams = Cameras(r.scenario['observers']); n = len(r.scenario['objects']); t = frame / r.fps
    moon, me = (reader.sample(t, x)[0] for x in (np.full(len(t), n + cams.count + 1), n + observer)); reader.close(); camera = r.scenario['observers'][int(observer[0])]['camera']; inside = np.zeros(len(t), bool)
    for k in range(0, len(t), 100000):
        cut = slice(k, k + 100000); rotation, offset = cams.pose(t[cut], observer[cut]); x, y, z = np.einsum('ni,nij->nj', moon[cut] - me[cut] - offset, rotation).T; z = np.where(z > 0, z, np.nan)
        inside[cut] = (np.abs(x / z) * r.focal < camera['width'] / 2) & (np.abs(y / z) * r.focal < camera['height'] / 2)
    return inside


def near_bright_star(r, stars, vmag):
    bright = stars[vmag <= STAR_MAG]; near = np.zeros(len(r.f), bool)
    for k in range(0, len(near), 100000):
        near[k:k + 100000] = (r.u[k:k + 100000] @ bright.T > math.cos(STAR_PX / r.focal)).any(1) if len(bright) else False
    return near


def moved_in_exposure(r):
    """Length in px that each target moves across the camera during the exposure, from its place one image earlier; 0 at the start of a pass."""
    order = np.lexsort((r.f, r.i, r.o)); o, i, f, xy = r.o[order], r.i[order], r.f[order], r.xy[order]; step = np.diff(f); same = (np.diff(o) == 0) & (np.diff(i) == 0) & (step == r.every); length = np.zeros(len(f))
    length[1:][same] = np.linalg.norm(np.diff(xy, axis=0), axis=1)[same] / step[same] * r.fps * r.settings['exposure_s']; out = np.zeros(len(f)); out[order] = length
    return out


def choose(r, stars, vmag, seed):
    """[dict(name, title, rule, observer, frame, instances)] in the order of RULES, and the names without any case, with the number of cases of each."""
    ok = r.counts; mag = r.mag; number = {}; chosen = []; taken = set(); eligible = {x['instance_id'] for x in r.score['objects'] if x['failed']} | set(r.score['not_found'])
    low, high = np.quantile(mag[ok], [SHARE, 1 - SHARE]) if ok.any() else (0, 0); keys, count = np.unique(r.key[ok], return_counts=True); length = moved_in_exposure(r); lost = ok & ~r.hit
    pools = {'bright': ok & (mag <= low), 'faint': ok & (mag >= high), 'near-star': ok & near_bright_star(r, stars, vmag), 'two-targets': ok & np.isin(r.key, keys[count >= 2]), 'streak': ok & (length == length[ok].max(initial=0)) & (length > 0),
             'moon': ok & moon_in_field(r, r.o, r.f), 'missed': lost & (mag < BRIGHT_MAG) if (lost & (mag < BRIGHT_MAG)).any() else lost, 'failed-orbit': ok & np.isin(r.i, list(eligible))}
    empty = r.plan[r.plan[:, 2] == chain.TARGET_FREE][:, :2]
    for k, (name, title, rule) in enumerate(RULES):
        rng = np.random.default_rng([seed, k])
        if name in pools:
            rows = np.flatnonzero(pools[name]); number[name] = len(rows); fresh = [x for x in rows.tolist() if (r.o[x], r.i[x], r.f[x] // round(60 * r.fps)) not in taken] or rows.tolist()      # another pass than the pictures before, if there is one
            if not fresh:
                continue
            x = fresh[int(rng.integers(len(fresh)))]; taken.add((r.o[x], r.i[x], r.f[x] // round(60 * r.fps))); same = np.flatnonzero((r.key == r.key[x]) & ok); others = [int(r.i[y]) for y in same if y != x]
            chosen.append(dict(name=name, title=title, rule=rule, observer=int(r.o[x]), frame=int(r.f[x]), focus=[int(r.i[x]), *(others[:1] if name == 'two-targets' else [])]))
        else:
            rows = r.false if name == 'false-alarm' else empty; number[name] = len(rows)
            if len(rows):
                o, f = rows[int(rng.integers(len(rows)))].tolist(); chosen.append(dict(name=name, title=title, rule=rule, observer=o, frame=f, focus=[]))
    return chosen, number


class Images:
    """Images of the chain, made again."""

    def __init__(self, r, stars, vmag):
        s = r.settings; self.r = r; start = chain.grid_start(s['frame_plan']['window_s'], r.every, r.fps); first = int(r.plan[0, 0])
        image_spots.setup(r.world, r.scenario, stars, vmag, {r.noise: s['sensors'][r.noise]}, s['star_removal'], start, r.every, first); self.scene = image_spots._WORK['scenes'][r.noise]; self.memory = None; self.worst = 0.0; self.made = 0
        q = self.scene.sensor; self.level = q.settings['pedestal_counts'] * q.gain + (q.sky_e if q.settings['noise'] else 0); self.sigma = math.sqrt(q.read_e**2 + q.sky_e + q.gain**2 / 12) if q.settings['noise'] else q.gain

    def take(self, observer, frame):
        """One image and what M1 finds in it, compared with the stored spots. Images of one camera must come in rising order."""
        w = image_spots._WORK; scene = self.scene; both = w['both']
        if both and (self.memory is None or self.memory.observer != observer or self.memory.last > frame):
            self.memory = image_spots.Memory(w['scenes'], w['optics'], observer)
        keep = self.memory.before(frame) if both else False; light, in_view = image_spots.compose(scene, observer, frame); counts = scene.sensor.counts(scene.sensor.expose(light, (observer, frame)))
        s = image_spots.search(self.r.noise, scene, observer, frame, counts, self.memory if both else None)
        if keep:
            self.memory.add(frame, {self.r.noise: counts})
        new, old = s['direction'][s['kind'] == m1.TARGET], self.r.stored(observer, frame)
        off = max([0.0, *(float(np.linalg.norm(old - x, axis=1).min()) for x in new)]) if len(old) else 0.0
        if len(new) != len(old) or off > SAME_SPOT_RAD:
            raise ValueError(f'camera {observer}, frame {frame}: the image made again gives {len(new)} spots, the chain stored {len(old)} (largest difference {off:.2g} rad). '
                             'The programs or the settings are not those of this chain; use the version named in its chain.json')
        self.worst = max(self.worst, off); self.made += 1; seen = [t for t in in_view if t['electrons'] > 0]
        rows, _ = score_m1_sensor.compare(s, [(t['instance_id'], t['u'], t['v'], t['mag'], t['electrons'], t['streak_px']) for t in seen], ())
        targets = [dict(id=t['instance_id'], u=t['u'], v=t['v'], mag=t['mag'], range_m=t['range_m'], streak=t['streak_px'], hit=bool(x[3]), spot=(t['u'] + x[4], t['v'] + x[5]) if x[3] else None) for t, x in zip(seen, rows)]
        return dict(counts=counts, spots=s, targets=targets, electrons=counts * scene.sensor.gain - self.level)

    def moon(self, observer, frame):
        """(u, v, radius of the disc M1 ignores) when the Moon is in front of the camera."""
        q = self.scene.sensor; r, bodies = score_m1_sensor.bodies_at(self.scene, observer, frame); b = bodies[1]; u, v, z = m1.project(b[None, :3], r, q.f, q.f, q.width / 2, q.height / 2)
        return (float(u[0]), float(v[0]), math.tan(b[3]) * q.f) if z[0] > 0 else None


def marks_of(shot, limit):
    """What M1 made of the image, against the truth."""
    s = shot['spots']; marks = [('star', float(u), float(v), '') for u, v in zip(s['u'][s['kind'] == m1.STAR], s['v'][s['kind'] == m1.STAR])]; marks += [('fixed', float(u), float(v), '') for u, v in zip(s['u'][s['kind'] == star_removal.FIXED], s['v'][s['kind'] == star_removal.FIXED])]
    used = [t['spot'] for t in shot['targets'] if t['hit']]
    for k in np.flatnonzero(s['kind'] == m1.TARGET):
        if not any(math.hypot(s['u'][k] - x, s['v'][k] - y) < 1e-6 for x, y in used):
            marks.append(('false', float(s['u'][k]), float(s['v'][k]), '假警報'))
    for t in shot['targets']:
        kind = 'found' if t['hit'] else 'dim' if t['mag'] > limit else 'missed'; marks.append((kind, t['u'], t['v'], f'{t["id"]}  V {t["mag"]:.1f}'))
    return marks


def why_missed(shot, t, camera):
    """What is at the place of a missed target, as far as the image tells."""
    s = shot['spots']; off = np.hypot(s['u'] - t['u'], s['v'] - t['v']); k = int(off.argmin()) if len(off) else -1; edge = min(t['u'], camera['width'] - t['u'], t['v'], camera['height'] - t['v'])
    if k >= 0 and off[k] < score_m1_sensor.MATCH_PX and s['kind'][k] != m1.TARGET:
        return {m1.STAR: '沒找到的原因：M1 把這裡的光點當成星星', star_removal.FIXED: '沒找到的原因：M1 認為這個光點相對星星不動', m1.EDGE: '沒找到的原因：光點被影像邊緣切到，位置不準，M1 不採用'}.get(int(s['kind'][k]), '沒找到的原因：M1 沒有把它當成目標')
    return f'目標中心離影像邊緣只有 {edge:.1f} 像素，光點不完整' if edge < 5 else 'M1 在這個位置沒有留下光點'


def name_star(images, marks, observer, frame, place, facts):
    """Writes the magnitude next to the mark of the brightest star near this place."""
    scene = images.scene; q = scene.sensor; r, _ = score_m1_sensor.bodies_at(scene, observer, frame); u, v, z = m1.project(scene.stars, r, q.f, q.f, q.width / 2, q.height / 2); near = np.flatnonzero((z > 0) & (np.hypot(u - place[0], v - place[1]) < STAR_PX * 1.1))
    if len(near):
        k = near[scene.star_e[near].argmax()]; mag = -2.5 * math.log10(scene.star_e[k] / q.v0_e); facts.append(f'旁邊的亮星 V {mag:.1f}，離目標 {math.hypot(u[k] - place[0], v[k] - place[1]):.0f} 像素'); j = min(range(len(marks)), key=lambda i: math.hypot(marks[i][1] - u[k], marks[i][2] - v[k]))
        if marks[j][0] == 'star' and math.hypot(marks[j][1] - u[k], marks[j][2] - v[k]) < score_m1_sensor.MATCH_PX:
            marks[j] = (*marks[j][:3], f'亮星  V {mag:.1f}')


def draw_images(r, images, chosen, output):
    """Writes the marked pictures; returns what index.md says about each, and the raw pixel values."""
    raw, words = {}, dict(point='一個點', elongated='拉長的點', line='明顯的線'); blur = images.scene.sensor.sigma
    for number, c in enumerate(chosen, 1):
        progress('素材影像', number - 1, len(chosen)); o, f = c['observer'], c['frame']; shot = images.take(o, f); camera = r.scenario['observers'][o]['camera']; limit = camera.get('limiting_mag', math.inf); marks = marks_of(shot, limit); by_id = {t['id']: t for t in shot['targets']}
        focus = [(by_id[i]['u'], by_id[i]['v']) for i in c['focus'] if i in by_id] or [m[1:3] for m in marks if m[0] == 'false'][:1] or [(camera['width'] / 2, camera['height'] / 2)]
        kinds = [m[0] for m in marks]; facts = [f'世界的種子 {r.scenario.get("seed")}，第 {o} 號相機，第 {f / r.fps:.1f} 秒', f'M1 在這張影像認出並去除 {kinds.count("star")} 顆星，留下 {kinds.count("found") + kinds.count("false")} 個光點']
        for i in c['focus']:
            if i in by_id:
                t = by_id[i]; kind = streaks.KINDS[int(streaks.kind(t['streak'], blur))]; facts.append(f'目標 {i}：V {t["mag"]:.1f}，距離 {t["range_m"] / 1000:,.0f} 公里，曝光時移動 {t["streak"]:.2f} 像素（{words[kind]}），{"有找到" if t["hit"] else "沒找到"}')
                if not t['hit']:
                    facts.append(why_missed(shot, t, camera))
        if c['name'] == 'near-star' and focus:
            name_star(images, marks, o, f, focus[0], facts)
        moon = images.moon(o, f) if c['name'] == 'moon' else None
        if moon:
            marks.append(('moon', *moon)); facts.append('黃圈內 M1 一律不看。模擬沒有畫出月球表面，真的相機會看到很亮的月球')
        facts.append('模擬影像。左圖的亮度調過、光點畫大了一點，方便眼睛看；標記是事後用真實位置比對的，M1 看不到這些答案')
        c.update(file=f'{number:02d}-{c["name"]}.png', facts=facts, marks={k: kinds.count(k) for k in drawing.MARKS if k in kinds}); drawing.still(output / c['file'], f'{number}. {c["title"]}', f'挑選規則：{c["rule"]}', shot['electrons'], images.sigma, marks, focus, facts, 3 if c['name'] == 'near-star' else 6)
        raw[f'image_{number:02d}'] = shot['counts'].astype(np.uint16)
    progress('素材影像', len(chosen), len(chosen))
    return raw


def choose_pass(r, seed):
    """Rows of one pass: a found object, every image brighter than BRIGHT_MAG, at least CLIP_LEAST_S long; chosen by the seed. None if there is no such pass."""
    found = {x['instance_id'] for x in r.score['objects']}; passes = []; order = np.lexsort((r.f, r.i, r.o)); order = order[r.counts[order]]; o, i, f = r.o[order], r.i[order], r.f[order]
    cut = np.flatnonzero(np.r_[True, (np.diff(o) != 0) | (np.diff(i) != 0) | (np.diff(f) > data.pass_gap_frames(r.fps))]) if len(f) else []
    for a, b in zip(cut, [*cut[1:], len(f)]):
        rows = order[a:b]
        if int(i[a]) in found and (f[b - 1] - f[a]) / r.fps >= CLIP_LEAST_S and r.mag[rows].max() < BRIGHT_MAG:
            passes.append(rows)
    return (passes[int(np.random.default_rng([seed, 100]).integers(len(passes)))], len(passes)) if passes else (None, 0)


def draw_clip(r, images, rows, output, ffmpeg):
    o, i = int(r.o[rows[0]]), int(r.i[rows[0]]); planned = r.plan[r.plan[:, 0] == o, 1]; planned = planned[(planned >= r.f[rows[0]]) & (planned <= r.f[rows[-1]])]; step = math.ceil(len(planned) / CLIP_IMAGES); frames = planned[::step].tolist(); q = images.scene.sensor
    trail, hits, rate = [], 0, CLIP_FPS; speed = step * r.every / r.fps * rate; mb = None
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp); (tmp / 'size.json').write_text(json.dumps(dict(width=q.width, height=q.height + 96)), encoding='utf-8'); listing = []
        for k, f in enumerate(frames):
            progress('素材短片', k, len(frames)); shot = images.take(o, f); t = next((t for t in shot['targets'] if t['id'] == i), None); hits += bool(t and t['hit'])
            if t and t['hit']:
                trail.append(t['spot'])
            head = f'目標 {i} 經過第 {o} 號相機　第 {f / r.fps:.1f} 秒' + (f'　V {t["mag"]:.1f}　{t["range_m"] / 1000:,.0f} 公里' if t else ''); foot = f'綠圈：M1 在這張找到的目標　藍線：到目前為止找到的位置　播放速度 {speed:g} 倍　模擬影像'
            drawing.clip_frame(tmp / f'{k:04d}.png', shot['electrons'], images.sigma, trail, (t['u'], t['v']) if t else None, bool(t and t['hit']), head, foot); listing.append(dict(rgb=f'{k:04d}.png', manifest='size.json', timestamp_s=k / rate))
        progress('素材短片', len(frames), len(frames)); video.encode(tmp, listing, ffmpeg, rate); clip = (tmp / 'preview.mp4').read_bytes(); (output / 'pass.mp4').write_bytes(clip); mb = len(clip) / 1e6
    return dict(file='pass.mp4', observer=o, instance_id=i, first_s=frames[0] / r.fps, last_s=frames[-1] / r.fps, images=len(frames), found=hits, seconds=len(frames) / rate, speed=speed, megabytes=round(mb, 2))


def draw_orbits(r, output):
    """All orbits that count for an object, and those from several tracklets that show something else."""
    mine = {x['orbit']: x for x in r.score['objects']}; lines, single = [], 0
    for k, e in enumerate(r.catalogue['orbits']):
        if k not in mine and len(e['tracklets']) < 2:
            single += 1; continue
        x = np.array(e['state']); a = float(orbit.elements(x[None, :3], x[None, 3:])['a_m'][0])
        if e.get('hyperbolic') or not 0 < a < 1e9:
            continue
        t = np.linspace(0, 2 * math.pi * math.sqrt(a**3 / orbit.MU), 241); p, _, _ = orbit.propagate(np.tile(x[:3], (241, 1)), np.tile(x[3:], (241, 1)), t); lines.append((p, drawing.BLUE if k in mine else drawing.ORANGE))
    lines.sort(key=lambda x: x[1] == drawing.BLUE); others = sum(c == drawing.ORANGE for _, c in lines); n = len(r.scenario['objects']); m = len(r.scenario['observers']); reader = TrajectoryReader(r.world / 'native/trajectory.bin')
    where, _ = reader.sample(np.zeros(m), n + np.arange(m)); reader.close(); legend = [('line', drawing.BLUE, f'合格物體的軌道（{len(lines) - others} 條）'), ('line', drawing.ORANGE, f'其他算出的軌道（{others} 條）'), ('dot', drawing.AQUA, f'觀測衛星（{m} 顆，第 0 秒的位置）')]
    drawing.orbits_picture(output / 'orbits.png', '找到的軌道', '每條線是只用相機角度算出來的一條軌道，照比例畫；淡色的部分在地球後面', lines, [(where, drawing.AQUA)], sensor_scene.EARTH_A, [x for x in legend if '（0 ' not in x[2]])
    return dict(eligible=len(lines) - others, others=others, single=single)


def number_text(x):
    return '沒有' if x is None else f'{x:,.0f}' if abs(x) >= 100 else f'{x:.3g}' if abs(x) >= 0.001 or x == 0 else f'{x:.{1 - math.floor(math.log10(abs(x)))}f}'.rstrip('0')


def basis_of(score):
    """What the thresholds of a score are called: those of 07 only when they are the ones of the contract."""
    contract = json.loads(score_od.DEFAULT_CONFIG.read_text(encoding='utf-8'))
    return '07 規格第 3 節的門檻' if all(score[k] == contract[k] for k in ('limits', 'targets')) else '這次評分用的門檻（不是 07 規格的）'


# what no number of a simulated run shows, whatever the world is
NOT_SHOWN = ['不可以說一個世界「達標」就是版本驗收達標。07 要求至少 3 個沒看過的世界，每一個都要達標。',
             '不可以說真的衛星也能這麼準。觀測衛星的位置、時間與相機指向直接用模擬的真實值，完全沒有誤差。',
             '不可以說這是持續更新的星表。軌道是全部觀測收齊以後一次算出來的。']


def draw_numbers(r, output):
    """The two charts and the two tables."""
    s = r.score; n = s['eligible']; passed = sum(not x['failed'] for x in s['objects']); targets = s['targets']; world = f'世界種子 {r.scenario.get("seed")}，{"含雜訊" if r.noise == "noisy" else "乾淨（沒有雜訊）"}的模擬影像，合格物體 {n} 個'
    rows = [('找到的物體', s['found_rate'], targets['found_rate'], f'{s["found"]}/{n} 個'), ('配對正確', s['pair_precision'], targets['pair_precision'], '同組的兩段真的是同一個'), ('軌道合格', s['orbit_pass'], targets['orbit_pass'], f'{passed}/{n} 個')]
    good = {k: sum(k not in x['failed'] for x in s['objects']) for k in s['limits']}; rows += [(PARAMETERS[k][0], s['parameter_pass'][k], targets['parameter_pass'], f'{good[k]}/{n} 個') for k in s['limits']]
    basis = basis_of(s); world += '' if basis.startswith('07') else f'。注意：{basis}'
    drawing.results_chart(output / 'chart-results.png', '成績和門檻', world, rows, basis); unit = lambda k: PARAMETERS[k][1]  # noqa: E731
    drawing.errors_chart(output / 'chart-errors.png', '每個物體的誤差是門檻的幾分之幾', world, [(PARAMETERS[k][0], f'{number_text(limit)} {unit(k)}'.strip(), [x[k] / limit if x[k] is not None else math.inf for x in s['objects']], f'{number_text(s["error_median"][k])} {unit(k)}'.strip()) for k, limit in s['limits'].items()])
    with (output / 'numbers.csv').open('w', encoding='utf-8-sig', newline='') as f:      # with a mark, so that Excel reads the Chinese
        w = csv.writer(f); w.writerow(['項目', '這個世界', '門檻', '是否達標', '說明']); w.writerows([name, '' if share is None else f'{share:.4f}', needed, '是' if share is not None and share >= needed else '否', detail] for name, share, needed, detail in rows)
        w.writerow([]); w.writerow(['誤差', '中位數', '85% 的物體小於', '單一物體的門檻', '單位']); w.writerows([PARAMETERS[k][0], s['error_median'][k], s['error_p85'][k], limit, unit(k)] for k, limit in s['limits'].items())
    with (output / 'objects.csv').open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f); w.writerow(['物體編號', '看到幾次', *(f'{a}誤差{f"（{b}）" if b else ""}' for a, b in PARAMETERS.values()), '超過門檻的項目']); w.writerows([x['instance_id'], x['passes'], *(x[k] for k in PARAMETERS), '、'.join(PARAMETERS[k][0] for k in x['failed'])] for x in s['objects'])
        w.writerows([i, '', *[''] * len(PARAMETERS), '沒找到'] for i in s['not_found'])
    return rows


def rate_text(r):
    ok = r.counts; bright = ok & (r.mag < BRIGHT_MAG); share = lambda x: f'{100 * r.hit[x].mean():.1f}%' if x.any() else '沒有'  # noqa: E731
    lost = bright & ~r.hit; camera = r.scenario['observers'][int(r.plan[0, 0])]['camera']; margin = np.minimum(r.xy, np.array([camera['width'], camera['height']]) - r.xy).min(1)
    edge = f'亮於 V {BRIGHT_MAG:g} 卻沒找到的有 {int(lost.sum()):,} 個，其中 {int((margin[lost] < 3).sum()):,} 個離影像邊緣不到 3 像素。' if lost.any() else ''
    return f'整個世界做了 {len(r.plan):,} 張影像，裡面有 {int(ok.sum()):,} 個「目標影像」（一個目標出現在一張影像裡算一個，比相機極限暗的不算）。M1 在單張影像找到其中 {share(ok)}；亮於 V {BRIGHT_MAG:g} 的找到 {share(bright)}。{edge}假警報共 {len(r.false):,} 個，平均每張 {len(r.false) / len(r.plan):.2f} 個。'


def write_index(r, chosen, number, clip, orbits, rows, images, a, command, output):
    seed = r.scenario.get('seed'); s = r.score; sealed = seed in score_m1_sensor.FORBIDDEN_SEEDS; now = git_state(ROOT.parent); basis = basis_of(s); kind = '含雜訊（感測器與天空的雜訊）' if r.noise == 'noisy' else '乾淨（沒有加雜訊，只有四捨五入）'
    role = '封存世界（驗收或展示用，調整方法時沒有看過）' if sealed else '**開發世界：調整方法時看過它，成績不能當驗收結果**'; no_case = [title for name, title, _ in RULES if not number[name]]; lines = [
        f'# 報告素材包：世界 {seed}', '', '這個資料夾的檔案都可以直接打開，放進報告或投影片。**所有影像都是模擬的，不是真的相機拍的。**', '',
        '## 先看這幾個數字', '', f'下面的「門檻」是 {basis}。合格物體 {s["eligible"]} 個（門檻：至少 {s["targets"]["eligible"]} 個）。', '', '| 項目 | 這個世界 | 門檻 | 達標 |', '|---|---|---|---|', *(f'| {name} | {"沒有" if v is None else f"{100 * v:.1f}%"}（{detail}） | ≥ {100 * need:g}% | {"是" if v is not None and v >= need else "**否**"} |' for name, v, need, detail in rows[:3]),
        f'| 位置誤差的中位數 | {number_text(s["error_median"]["pos_err_m"])} 公尺 | 單一物體 {number_text(s["limits"]["pos_err_m"])} 公尺 | |', '', rate_text(r), '', '![成績和門檻](chart-results.png)', '', '![誤差](chart-errors.png)', '',
        f'- `chart-results.png`：找到率、配對率、軌道合格率、每項參數，和{basis}比較。', '- `chart-errors.png`：每個物體每項參數的誤差，除以那一項的門檻。', '- `numbers.csv`：上面兩張圖的數字。`objects.csv`：每個物體一列。都可以用 Excel 打開。', '']
    if clip:
        lines += ['## 短片', '', f'[pass.mp4](pass.mp4)：目標 {clip["instance_id"]} 經過第 {clip["observer"]} 號相機，第 {clip["first_s"]:.1f} 到 {clip["last_s"]:.1f} 秒。片長 {clip["seconds"]:.0f} 秒，播放速度是真實的 {clip["speed"]:g} 倍。片中 {clip["images"]} 張影像，M1 找到目標 {clip["found"]} 張。',
                  f'規則：從「找到的物體、每一張都亮於 V {BRIGHT_MAG:g}、至少 {CLIP_LEAST_S:g} 秒」的 {clip["choices"]} 次經過中抽一次。所以短片是順利的情況，不代表暗的目標。', '']
    else:
        lines += ['## 短片', '', f'沒有短片：{a.clip_reason}。', '']
    lines += ['## 軌道', '', '![找到的軌道](orbits.png)', '', f'`orbits.png`：合格物體的 {orbits["eligible"]} 條軌道' + (f'，加上其他由兩段以上觀測算出的 {orbits["others"]} 條' if orbits['others'] else '') + f'。只有一段觀測、不能確認的 {orbits["single"]} 條沒有畫。', '',
              '## 影像', '', f'一共 {len(chosen)} 張。每張左邊是整張影像（亮度調過，光點畫大了一點），右邊是放大圖、圖例與說明。**照下面的規則抽籤挑選，不是挑好看的**；有失敗的情況就一定會放。', '']
    for c in chosen:
        lines += [f'### {c["file"][:2]}　{c["title"]}', '', f'![{c["title"]}]({c["file"]})', '', f'- 規則：{c["rule"]}。符合的有 {number[c["name"]]:,} 個。', *(f'- {x}。' for x in c['facts'][:-1]), '']
    if no_case:
        lines += [f'這個世界沒有這些情況，所以沒有圖：{"、".join(no_case)}。', '']
    lines += ['地球：影像鏈只做地球不在畫面內的影像，所以沒有地球在旁邊的圖。', '', '`raw-images.npz`：上面每一張的原始像素值，無損壓縮（`image_01` 對應圖 01，16 位元整數，單位是感測器的計數）。讀法：`numpy.load("raw-images.npz")["image_01"]`。', '',
              '## 不可以這樣說', '', '- 不可以說這是真的相機、真的衛星拍的影像。目標、星空、雜訊都是程式算出來的。', *(f'- {x}' for x in NOT_SHOWN), *([] if sealed else ['- 不可以說這是驗收成績。這是開發世界，方法是看著這類世界調整的；驗收看沒看過的世界。']), '- 不可以用這幾張圖估計成功率或失敗率：每種情況各抽一張，失敗的比例因此比實際高很多。比例請用上面的數字。',
              '- 不可以說程式自己知道哪個是對的。綠圈、紅框、菱形是事後拿真實位置比對畫上去的，M1 到 M5 沒有用到。', '- 不可以說月球或地球在旁邊也沒問題。月球表面的亮光與鏡頭裡的散射光沒有模擬。',
              *(['- 不可以說含雜訊的相機也有這個成績。這裡的影像沒有加雜訊。'] if r.noise == 'clean' else []), '- 不可以說對所有衛星都有這個準確度。這是設計過的世界：物體夠亮，而且至少看到 3 次；軌道只算兩個質點間的重力。', '',
              '## 怎麼重做', '', '```powershell', command, '```', '', '| 項目 | 內容 |', '|---|---|', f'| 世界 | 種子 {seed}，{role} |', f'| 影像 | {kind}，雜訊種子 {r.settings["sensors"][r.noise]["noise_seed"]}，每 {r.every} 幀一張 |', f'| 抽籤的種子 | {a.seed} |',
              f'| 做這個素材包的程式 | commit `{now["commit"][:12]}`{"（有未提交的修改）" if now["dirty"] else ""} |', f'| 光點 | commit `{r.meta["provenance"]["commit"][:12]}` |', f'| 軌道 | commit `{r.catalogue["provenance"]["commit"][:12]}`{"（有未提交的修改）" if r.catalogue["provenance"]["dirty"] else ""} |', f'| 評分 | commit `{s["provenance"]["commit"][:12]}`{"（有未提交的修改）" if s["provenance"]["dirty"] else ""} |',
              f'| 檢查 | 重做的 {images.made} 張影像（含短片）再跑一次 M1，光點和影像鏈存下來的逐一相同，方向最多差 {images.worst:.1g} 弧度 |', '']
    (output / 'index.md').write_text('\n'.join(lines), encoding='utf-8')
    record = dict(schema=SCHEMA, provenance=now, seed=seed, noise=r.noise, pick_seed=a.seed, cases=number, images=[{k: v for k, v in c.items() if k != 'facts'} for c in chosen], clip=clip, orbits=orbits, checked_images=images.made, largest_difference_rad=images.worst)
    (output / 'pack.json').write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding='utf-8')


ACCEPTANCE_SEEDS = {101, 102, 103}      # 07 section 3: the three worlds nobody looked at while the method was made


def title_of(seeds, noise, basis):
    """Only the three acceptance worlds, on clean images, against the thresholds of 07, are called the acceptance."""
    return '驗收成績' if sorted(seeds) == sorted(ACCEPTANCE_SEEDS) and noise == 'clean' and basis.startswith('07') else '成績和門檻'


def from_scores(argv):
    """Charts and tables of several scored worlds from their score.json alone. No world, chain or catalogue is opened."""
    ap = argparse.ArgumentParser(prog='make_report_pack.py --from-scores', description=from_scores.__doc__)
    ap.add_argument('scores', nargs='+', help='<world seed>=<score.json>'); ap.add_argument('--noise', choices=['clean', 'noisy'], required=True, help='of the images the scores are of; score.json does not say')
    ap.add_argument('--source', required=True, help='where the files are from, for example branch and commit'); ap.add_argument('--output', type=Path, required=True, help='one .html file, must not exist'); a = ap.parse_args(argv)
    if a.output.exists():
        ap.error(f'{a.output} exists; choose a new file')
    if not drawing.has_chinese_font():
        ap.error('no Chinese font found (msjh.ttc); the labels would be empty boxes')
    seeds = [x.split('=', 1)[0] for x in a.scores]; got = [json.loads(Path(x.split('=', 1)[1]).read_text(encoding='utf-8')) for x in a.scores]
    if len({int(x) for x in seeds}) != len(seeds):
        ap.error('the same world is given twice')
    if len({json.dumps(s, sort_keys=True) for s in got}) != len(got):
        ap.error('the same score is given twice')
    if len({json.dumps([s['limits'], s['targets']]) for s in got}) != 1:
        ap.error('these scores used different thresholds; they cannot stand in one table')
    basis = basis_of(got[0]); limits, targets = got[0]['limits'], got[0]['targets']; unit = lambda k: PARAMETERS[k][1]  # noqa: E731
    sealed = all(int(x) in score_m1_sensor.FORBIDDEN_SEEDS for x in seeds); all_met = all(all(s['targets_met'].values()) for s in got); heads = [f'世界 {x}' for x in seeds]
    percent = lambda v, need: ('沒有' if v is None else f'{100 * v:.1f}%', v is not None and v >= need)  # noqa: E731
    rows = [('合格物體數', f'至少 {targets["eligible"]} 個', [(f'{s["eligible"]} 個', s['eligible'] >= targets['eligible']) for s in got])]
    rows += [(name, f'至少 {100 * targets[k]:g}%', [percent(s[k], targets[k]) for s in got]) for k, name in (('found_rate', '找到的物體'), ('pair_precision', '配對正確'), ('orbit_pass', '軌道合格'))]
    rows += [(f'{PARAMETERS[k][0]}合格', f'至少 {100 * targets["parameter_pass"]:g}%', [percent(s['parameter_pass'][k], targets['parameter_pass']) for s in got]) for k in limits]
    kind = '含雜訊' if a.noise == 'noisy' else '乾淨（沒有加雜訊）'; role = '沒看過的世界' if sealed else '世界（不全是沒看過的）'
    note = f'{len(got)} 個{role}，{kind}的模擬影像。門檻是 {basis}。' + (f'{len(got)} 個世界全部達標。' if all_met else '有世界沒有達標。')
    foot = ['限制：全部是電腦模擬，不是真的相機或衛星；沒有驗證真的硬體。', '觀測衛星的位置、時間、相機指向用模擬的真實值，沒有誤差。軌道是觀測收齊後一次算的，不是持續更新的星表。',
            ('影像沒有加雜訊，含雜訊的成績另計。' if a.noise == 'clean' else '雜訊是模型，不是量出來的。') + '月球表面亮光與鏡頭散射光沒有模擬；軌道只算兩個質點的重力。']
    medians = [(f'{PARAMETERS[k][0]}誤差中位數', f'{number_text(limit)} {unit(k)}'.strip(), [f'{number_text(s["error_median"][k])} {unit(k)}'.strip() for s in got]) for k, limit in limits.items()]
    lost = '漏配（列出，不是及格條件）：' + '；'.join(f'世界 {x} {s["pairs"]["eligible"]["missed"]}/{s["pairs"]["eligible"]["total"]} 對' for x, s in zip(seeds, got)) + '。'
    meaning = '漏配是合格物體的兩段觀測本來應該配成一對、卻沒有配在一起' + ('；每個合格物體仍然都找到了。' if all(s['found'] == s['eligible'] for s in got) else '。')
    with tempfile.TemporaryDirectory() as tmp:
        first, second = Path(tmp) / 'a.png', Path(tmp) / 'b.png'
        title = title_of([int(x) for x in seeds], a.noise, basis); drawing.table_picture(first, title, note, heads, rows, [lost, meaning, *foot])
        pooled = [[x[k] for s in got for x in s['objects']] for k in limits]
        drawing.errors_chart(second, '每個物體的誤差是門檻的幾分之幾', f'{len(got)} 個世界的物體畫在一起（{"、".join(seeds)}），{kind}的模擬影像。門檻是 {basis}。',
                             [(PARAMETERS[k][0], f'{number_text(limit)} {unit(k)}'.strip(), [v / limit if v is not None else math.inf for v in values], f'{number_text(float(np.median([v for v in values if v is not None])))} {unit(k)}'.strip() if any(v is not None for v in values) else '沒有')
                              for (k, limit), values in zip(limits.items(), pooled)], foot)
        pictures = [base64.b64encode(p.read_bytes()).decode() for p in (first, second)]
    cell = lambda x, tag='td': f'<{tag}>{html.escape(str(x))}</{tag}>'  # noqa: E731
    table = lambda head, body: '<table><tr>' + ''.join(cell(x, 'th') for x in head) + '</tr>' + ''.join('<tr>' + ''.join(map(cell, row)) + '</tr>' for row in body) + '</table>'  # noqa: E731
    commits = sorted({s['provenance']['commit'][:12] + ('（有未提交的修改）' if s['provenance']['dirty'] else '') for s in got}); now = git_state(ROOT.parent)
    page = ['<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><title>BASTION 成績圖表</title>',
            '<style>body{font-family:"Microsoft JhengHei",sans-serif;max-width:1100px;margin:24px auto;padding:0 16px;background:#fcfcfb;color:#0b0b0b}img{width:100%;height:auto}table{border-collapse:collapse;margin:12px 0}td,th{border:1px solid #c3c2b7;padding:6px 12px;text-align:left}</style>',
            '<h1>BASTION 成績圖表</h1>', f'<h2>{title}</h2>', f'<p>{html.escape(note)}</p>', '<p>圖可以按右鍵另存，直接放進投影片。</p>',
            *(f'<p><img alt="{alt}" src="data:image/png;base64,{x}"></p>' for alt, x in zip(('成績和門檻', '誤差'), pictures)),
            '<h2>表格</h2>', table(['項目', '門檻', *heads], [[name, needed, *(f'{v}（{"達標" if met else "未達標"}）' for v, met in cells)] for name, needed, cells in rows]),
            f'<p><b>{html.escape(lost)}</b><br>{html.escape(meaning)}</p>',
            table(['項目', '單一物體的門檻', *heads], [[name, needed, *values] for name, needed, values in medians]),
            '<h2>不可以這樣說</h2><ul>', *(f'<li>{html.escape(x)}</li>' for x in ['不可以說這是真的相機、真的衛星拍的影像。', *NOT_SHOWN, *([] if sealed else ['不可以說這是驗收成績：裡面有調整方法時看過的世界。']), *foot[2:]]), '</ul>',
            '<h2>來源</h2>', f'<p>只讀了評分檔 <code>score.json</code>，沒有打開任何世界。來源：{html.escape(a.source)}。評分用的程式 commit：{"、".join(commits)}。做這一頁的程式 commit：{now["commit"][:12]}{"（有未提交的修改）" if now["dirty"] else ""}。</p></html>']
    a.output.parent.mkdir(parents=True, exist_ok=True); a.output.write_text('\n'.join(page), encoding='utf-8'); print(f'{len(got)} scores, {a.output.stat().st_size / 1e6:.1f} MB: {a.output}', flush=True)
    return 0


def find_ffmpeg(cache):
    name = Path(json.loads((ROOT / 'dependencies/ffmpeg.lock.json').read_text(encoding='utf-8'))['name']).stem; return cache / 'ffmpeg' / name / 'bin/ffmpeg.exe'


def read_stars(path, settings):
    """The stars the chain was run with."""
    with np.load(path) as z:
        near = z['vmag'] <= settings['star_limit_mag']; stars, vmag = z['direction'][near], z['vmag'][near]
    if hashlib.sha256(stars.tobytes() + vmag.tobytes()).hexdigest() != settings['stars_sha256']:
        raise ValueError(f'{path} is not the star cache of this chain')
    return stars, vmag


def fill(output, a, command, r, images, chosen, number):
    raw = draw_images(r, images, chosen, output); np.savez_compressed(output / 'raw-images.npz', **raw); rows = draw_numbers(r, output); orbits = draw_orbits(r, output); clip = None
    if a.clip:
        found, count = choose_pass(r, a.seed); a.clip_reason = '沒有夠長又夠亮的經過'
        if found is not None:
            clip = dict(draw_clip(r, images, found, output, a.ffmpeg), choices=count)
    write_index(r, chosen, number, clip, orbits, rows, images, a, command, output); return clip


def make(a, command):
    began = time.perf_counter(); r = Result(a); stars, vmag = read_stars(a.stars, r.settings)
    if not drawing.has_chinese_font():
        raise ValueError('no Chinese font found (msjh.ttc); the labels would be empty boxes')
    chosen, number = choose(r, stars, vmag, a.seed); images = Images(r, stars, vmag); a.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=a.output.parent, prefix='report-pack-') as tmp:       # a pack that was not finished leaves nothing behind
            folder = Path(tmp) / 'pack'; folder.mkdir(); clip = fill(folder, a, command, r, images, chosen, number); folder.rename(a.output)
    finally:
        images.scene.reader.close()
    size = sum(p.stat().st_size for p in a.output.iterdir()) / 1e6; print(f'{len(chosen)} images, {"one clip" if clip else "no clip"}, {size:.1f} MB, {time.perf_counter() - began:.0f} s: {a.output / "index.md"}', flush=True)


def shown(argv):
    return 'py -B Simulation\\tools\\make_report_pack.py ' + ' '.join(f'"{x}"' if ' ' in x else x for x in argv)


def main(argv=None):
    argv = [str(x) for x in (sys.argv[1:] if argv is None else argv)]
    if argv[:1] == ['--from-scores']:
        return from_scores(argv[1:])
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--world', type=Path, required=True); ap.add_argument('--chain', type=Path, required=True, help='with <noise>/detections.npz and <noise>/<result>/catalogue.json, score.json'); ap.add_argument('--stars', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True, help='must not exist'); ap.add_argument('--noise', choices=['clean', 'noisy'], help='default: the only one the chain has'); ap.add_argument('--result', default='od'); ap.add_argument('--score', type=Path, help='default: score.json next to the catalogue')
    ap.add_argument('--seed', type=int, default=0, help='of the choice of images'); ap.add_argument('--no-clip', dest='clip', action='store_false'); ap.add_argument('--setup-cache', type=Path, default=ROOT / '.setup-cache', help='a git worktree has none: give that of the main folder')
    ap.add_argument('--release', type=Path, help='release record of the lab job; only for sealed seeds'); a = ap.parse_args(argv); a.clip_reason = '執行時加了 --no-clip'; a.ffmpeg = find_ffmpeg(a.setup_cache)
    if a.output.exists():
        ap.error(f'{a.output} exists; choose a new folder')
    try:
        if a.clip and not a.ffmpeg.is_file():
            raise ValueError(f'no ffmpeg at {a.ffmpeg}; give --setup-cache, install it with Setup-VideoEncoder.ps1, or leave out the clip with --no-clip')
        if a.noise is None:
            there = [x for x in ('clean', 'noisy') if (a.chain / x / a.result / 'catalogue.json').is_file()]
            if len(there) != 1:
                raise ValueError(f'{a.chain}: orbits of {" and ".join(there) or "no"} images found; choose with --noise')
            a.noise = there[0]
        make(a, shown(argv))
    except (ValueError, OSError, KeyError, video.VideoError) as error:
        print(f'ERROR: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
