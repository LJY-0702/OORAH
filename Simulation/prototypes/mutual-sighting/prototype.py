"""丟棄式互拍原型。標準函式庫、小型直線運動；禁止正式程式匯入。

python -B prototype.py --check --report <系統暫存目錄>/mutual-report.json
--check-html additionally compares the offline page's calculator using Node, if installed.
No GMAT, Unreal, network, catalogue updates, or collision-probability calculation.
"""
import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
import subprocess
import sys
import time

C = 299792458.0
ARCSEC = 180 * 3600 / math.pi
WIDTH, HEIGHT = 1280, 960
FOV, FPS, EXPOSURE = 17.29, 10, 0.01
FOCAL = WIDTH / (2 * math.tan(math.radians(FOV) / 2))
GATE = 10.0  # inference: only an example. A real gate must follow from catalogue + measurement uncertainty.
TIE = 1e-6   # arcsec; closer than this is the same direction (rounding is about 1e-11)
NEIGHBOUR = {'close': 25.0, 'missing': 1000.0}  # metres from B to C
NODES = [(0, 0.5688888888888889), (-0.5384693101056831, 0.4786286704993665),
         (0.5384693101056831, 0.4786286704993665), (-0.906179845938664, 0.2369268850561891),
         (0.906179845938664, 0.2369268850561891)]
CASES = ('simultaneous', 'asynchronous', 'close', 'missing', 'ambiguous')


def add(a, b):
    return tuple(x + y for x, y in zip(a, b))


def sub(a, b):
    return tuple(x - y for x, y in zip(a, b))


def scale(a, k):
    return tuple(x * k for x in a)


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def norm(a):
    return math.sqrt(dot(a, a))


def unit(a):
    return scale(a, 1 / norm(a))


def separation(a, b):
    cross = (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])
    return math.atan2(norm(cross), dot(a, b)) * ARCSEC


@dataclass(frozen=True)
class State:
    p: tuple
    v: tuple

    def at(self, t):
        return add(self.p, scale(self.v, t))


@dataclass(frozen=True)
class Camera:
    observer_id: str
    satellite_id: str
    navigation: State
    yaw: float
    pitch: float = 0.0

    def axes(self):
        y, p = self.yaw, self.pitch
        return ((-math.sin(y), math.cos(y), 0),
                (-math.sin(p)*math.cos(y), -math.sin(p)*math.sin(y), math.cos(p)),
                (math.cos(p)*math.cos(y), math.cos(p)*math.sin(y), math.sin(p)))


@dataclass(frozen=True)
class Detection:
    # Deliberately has NO target identity or target state.
    observer_id: str
    satellite_id: str
    timestamp_s: float
    exposure_tag: str
    exposure_s: float
    direction: tuple
    pixel: tuple


def midpoint(timestamp, tag, exposure=EXPOSURE):
    return timestamp + {'start': exposure/2, 'mid': 0, 'end': -exposure/2}[tag]


def stamp(mid, tag):
    return mid - {'start': EXPOSURE/2, 'mid': 0, 'end': -EXPOSURE/2}[tag]


def ray(camera, target, receive, light_time):
    observer = camera.navigation.at(receive)
    delay = 0.0
    if light_time:
        for _ in range(8):
            delay = norm(sub(target.at(receive - delay), observer)) / C
    return sub(target.at(receive - delay), observer), delay


def project(camera, d):
    right, down, forward = camera.axes()
    z = dot(d, forward)
    if z <= 0:
        return None
    return WIDTH/2 + FOCAL*dot(d, right)/z, HEIGHT/2 + FOCAL*dot(d, down)/z


def unproject(camera, pixel):
    right, down, forward = camera.axes()
    return unit(add(forward, add(scale(right, (pixel[0]-WIDTH/2)/FOCAL),
                                 scale(down, (pixel[1]-HEIGHT/2)/FOCAL))))


def predicted(camera, target, mid, light_time, reference=False):
    if reference:
        # Independent scalar angular projection, closed-form retarded time,
        # and Simpson integration, rather than axes/dot, fixed point, Gauss nodes.
        samples = [(mid + EXPOSURE*(i/32 - 0.5), (1 if i in (0, 32) else 4 if i % 2 else 2)/96)
                   for i in range(33)]
        pairs = [reference_pixel(camera, target, t, light_time) for t, _ in samples]
    else:
        samples = [(mid + EXPOSURE*x/2, w/2) for x, w in NODES]
        pairs = [project(camera, ray(camera, target, t, light_time)[0]) for t, _ in samples]
    if any(p is None for p in pairs):
        return None
    return tuple(sum(p[k]*weight for p, (_, weight) in zip(pairs, samples)) for k in (0, 1))


def reference_pixel(camera, target, receive, light_time):
    a, b = camera.navigation, target
    d = [b.p[i] + b.v[i]*receive - a.p[i] - a.v[i]*receive for i in range(3)]
    if light_time:
        av = C*C - sum(x*x for x in b.v)
        bv = sum(d[i]*b.v[i] for i in range(3))
        rr = sum(x*x for x in d)
        delay = rr / (math.sqrt(bv*bv + av*rr) + bv)
        d = [d[i] - b.v[i]*delay for i in range(3)]
    y, p = camera.yaw, camera.pitch
    planar = d[0]*math.cos(y) + d[1]*math.sin(y)
    forward = planar*math.cos(p) + d[2]*math.sin(p)
    side = d[1]*math.cos(y) - d[0]*math.sin(y)
    down = d[2]*math.cos(p) - planar*math.sin(p)
    if forward <= 0:
        return None
    alpha = math.atan2(side, forward)
    beta = math.atan2(down, math.hypot(forward, side))
    return WIDTH/2 + FOCAL*math.tan(alpha), HEIGHT/2 + FOCAL*math.tan(beta)/math.cos(alpha)


def reference_direction(camera, pixel):
    # Independent scalar inverse; do not reuse the measured ray's axes/unproject.
    sx, sy = (pixel[0]-WIDTH/2)/FOCAL, (pixel[1]-HEIGHT/2)/FOCAL
    y, p = camera.yaw, camera.pitch
    v = (math.cos(p)*math.cos(y)-sx*math.sin(y)-sy*math.sin(p)*math.cos(y),
         math.cos(p)*math.sin(y)+sx*math.cos(y)-sy*math.sin(p)*math.sin(y),
         math.sin(p)+sy*math.cos(p))
    size = math.sqrt(sum(x*x for x in v))
    return tuple(x/size for x in v)


def image(camera, target, mid, light_time):
    """Sparse pixel-integrated Gaussian, uniform flux over a 10 ms exposure.

    Isolated source only; not M1, not blends, not Unreal. Omit tails beyond 5 pixels.
    """
    pixels = {}
    for x, w in NODES:
        p = project(camera, ray(camera, target, mid + EXPOSURE*x/2, light_time)[0])
        if p is None:
            continue
        u, v = p
        for yy in range(max(0, math.floor(v)-5), min(HEIGHT, math.floor(v)+6)):
            fy = (math.erf((yy+1-v)/math.sqrt(2)) - math.erf((yy-v)/math.sqrt(2))) / 2
            for xx in range(max(0, math.floor(u)-5), min(WIDTH, math.floor(u)+6)):
                fx = (math.erf((xx+1-u)/math.sqrt(2)) - math.erf((xx-u)/math.sqrt(2))) / 2
                pixels[xx, yy] = pixels.get((xx, yy), 0.0) + w/2*fx*fy
    flux = sum(pixels.values())
    centroid = (sum((x+0.5)*v for (x, y), v in pixels.items())/flux,
                sum((y+0.5)*v for (x, y), v in pixels.items())/flux) if flux else None
    return centroid, flux


def ground(detection, camera, catalogue, light_time, gate=GATE):
    """Only observable fields, own navigation and a ground catalogue enter here.

    Three rules on the same residuals, so that the effect of the gate (rule 1 against 2) and
    of asking for only one candidate (rule 2 against 3) can be told apart:
      1. nearest: the closest direction, however far;
      2. nearest_in_gate: the same, but only inside the gate;
      3. gated: the only candidate inside the gate.
    A tie is no answer for 1 and 2: neither name nor catalogue order may decide.
    """
    mid = midpoint(detection.timestamp_s, detection.exposure_tag, detection.exposure_s)
    ranked = []
    for identity, state in catalogue:
        p = predicted(camera, state, mid, light_time)
        if p is not None:
            ranked.append((separation(detection.direction, unproject(camera, p)), identity))
    ranked.sort()
    candidates = [name for angle, name in ranked if angle <= gate]
    tied = [name for angle, name in ranked if angle - ranked[0][0] <= TIE]
    nearest = tied[0] if len(tied) == 1 else None
    return dict(nearest=nearest, nearest_tied=tied if len(tied) > 1 else [],
                nearest_in_gate=nearest if nearest in candidates else None,
                gated=candidates[0] if len(candidates) == 1 else None,
                status='matched' if len(candidates) == 1 else 'uncertain' if candidates else 'unmatched',
                candidates=candidates, residuals=[dict(identity=n, arcsec=a) for a, n in ranked])


def scene():
    a = State((7000000.0, 0, 0), (0, 7500.0, 0))
    b = State((7200000.0, 100000.0, 10000.0), (0, -6500.0, 80.0))
    return a, b, (Camera('A.cam0', 'A', a, 0), Camera('B.cam0', 'B', b, math.pi))


def outcome(answer, truth):
    return 'undecided' if answer is None else 'right' if answer == truth else 'wrong'


def evaluate(case, light_time=True, tag='mid', selected_time=6.0, gate=GATE, catalogue_off_m=0.0, neighbour_m=None):
    """catalogue_off_m: the catalogue has B, and everything near it, this far towards -z of where it is."""
    if neighbour_m is None:
        neighbour_m = NEIGHBOUR.get(case)
    a, b, cameras = scene()
    rows = []
    for k, (camera, target, truth_id) in enumerate(zip(cameras, (b, a), ('B', 'A'))):
        mid = selected_time + (2 if case == 'asynchronous' and k else 0)
        pixel = predicted(camera, target, mid, light_time)
        reference = predicted(camera, target, mid, light_time, True)
        if pixel is None or not (0 <= pixel[0] < WIDTH and 0 <= pixel[1] < HEIGHT):
            continue
        detection = Detection(camera.observer_id, camera.satellite_id, stamp(mid, tag), tag,
                              EXPOSURE, unproject(camera, pixel), pixel)
        # The catalogue is built apart from the truth sidecar, in an adversarial order.
        if k:
            catalogue = [('B', b), ('A', a)]
        else:
            def listed(z):
                return State(add(b.p, (0, 0, z - catalogue_off_m)), b.v)
            catalogue = [('B', listed(0)), ('A', a)]
            if case == 'close':
                catalogue.insert(0, ('C', listed(neighbour_m)))
            if case == 'missing':
                catalogue[0] = ('C', listed(neighbour_m))
            if case == 'ambiguous':
                # A second, coincident catalogue hypothesis: no angle-only unique name.
                catalogue.insert(0, ('B-alternative', listed(0)))
        result = ground(detection, camera, catalogue, light_time, gate)
        raster, flux = image(camera, target, mid, light_time)
        direction_error = separation(detection.direction, reference_direction(camera, reference))
        image_error = math.dist(raster, reference)
        wrong_time = predicted(camera, target, detection.timestamp_s, light_time, True)
        no_delay = predicted(camera, target, mid, False, True)
        wrong_camera = Camera(camera.observer_id, camera.satellite_id, camera.navigation, camera.yaw+math.radians(0.1))
        wrong_axis = predicted(wrong_camera, target, mid, light_time, True)
        _, delay = ray(camera, target, mid, light_time)
        # Truth is used only below this point for scoring the independent outputs.
        rows.append(dict(observer_id=camera.observer_id, satellite_id=camera.satellite_id,
                         receive_mid_s=mid, timestamp_s=detection.timestamp_s, exposure_tag=tag,
                         exposure_start_s=mid-EXPOSURE/2, exposure_end_s=mid+EXPOSURE/2,
                         emit_mid_s=mid-delay, light_time_s=delay, direction=list(detection.direction),
                         pixel=list(pixel), reference_pixel=list(reference), image_centroid=list(raster), flux=flux,
                         direction_error_arcsec=direction_error, image_error_px=image_error,
                         omitted_light_time_arcsec=separation(detection.direction, unproject(camera, no_delay)),
                         unconverted_tag_arcsec=separation(detection.direction, unproject(camera, wrong_time)),
                         wrong_axis_arcsec=separation(detection.direction, unproject(camera, wrong_axis)),
                         # what was really looked at and compared; the time tag is not part of it
                         geometry=[camera.observer_id, mid, light_time],
                         decision=[camera.observer_id, mid, light_time, gate,
                                   [[name, list(state.p), list(state.v)] for name, state in catalogue]],
                         result=result, score=dict(truth=truth_id,
                         nearest=outcome(result['nearest'], truth_id),
                         nearest_in_gate=outcome(result['nearest_in_gate'], truth_id),
                         only_in_gate=outcome(result['gated'], truth_id))))
    opposition = separation(rows[0]['direction'], scale(rows[1]['direction'], -1)) if len(rows) == 2 else None
    return dict(case=case, light_time=light_time, tag=tag, gate_arcsec=gate, catalogue_off_m=catalogue_off_m,
                neighbour_m=neighbour_m, rows=rows, opposition_arcsec=opposition)


# scenario, gate (arcsec), catalogue error (m), distance of C (m); A's camera looking at B
EXAMPLES = [('missing', 10, 0, 1000), ('ambiguous', 10, 0, None), ('close', 40, 16, 25), ('missing', 10, 0, 5),
            ('close', 10, 16, 25), ('missing', 1100, 0, 1000), ('simultaneous', 10, 16, None), ('close', 30, 0, 25)]


def examples():
    """Chosen by hand to show each strength and each failure once; not a sample, so no rate follows."""
    return [evaluate(case, gate=gate, catalogue_off_m=off, neighbour_m=distance)
            for case, gate, off, distance in EXAMPLES]


def hand_values():
    """Raw values that verify_mutual_prototype.py compares with numbers worked out by hand."""
    a, b, cameras = scene()
    pitched = Camera('P.cam0', 'P', State((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)), 0.0, math.radians(5))
    ahead = State((200000.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    centre = (WIDTH/2, HEIGHT/2)
    without, from_a, from_b = (reference_events(cameras[0], b, False), reference_events(cameras[0], b, True),
                               reference_events(cameras[1], a, True))
    return dict(light_time_a_s=ray(cameras[0], b, 6.0, True)[1], light_time_b_s=ray(cameras[1], a, 6.0, True)[1],
                middle_of_start_tag_s=midpoint(6.0, 'start'), middle_of_mid_tag_s=midpoint(6.0, 'mid'),
                middle_of_end_tag_s=midpoint(6.0, 'end'), start_tag_of_middle_s=stamp(6.0, 'start'),
                mid_tag_of_middle_s=stamp(6.0, 'mid'), end_tag_of_middle_s=stamp(6.0, 'end'),
                pitched_row_vector=project(pitched, ray(pitched, ahead, 0.0, False)[0])[1],
                pitched_row_scalar=reference_pixel(pitched, ahead, 0.0, False)[1],
                pitched_axis_z_vector=unproject(pitched, centre)[2],
                pitched_axis_z_scalar=reference_direction(pitched, centre)[2],
                enter_no_light_time_s=without[0], leave_no_light_time_s=without[1],
                enter_a_s=from_a[0], leave_a_s=from_a[1], enter_b_s=from_b[0], leave_b_s=from_b[1])


def distinct(rows, key):
    """One row for each different thing: converted time tags and repeated scenarios are the same thing again."""
    return list({json.dumps(row[key]): row for row in rows}.values())


def reference_events(camera, target, light_time):
    # Different event oracle: closed-form ray + scalar angles + sub-frame root solve.
    def inside(t):
        p = reference_pixel(camera, target, t, light_time)
        return p is not None and 0 <= p[0] < WIDTH and 0 <= p[1] < HEIGHT
    edges = []
    for i in range(56):
        lo, hi = i/4, (i+1)/4
        before = inside(lo)
        if before == inside(hi):
            continue
        for _ in range(45):
            mid = (lo+hi)/2
            if inside(mid) == before:
                lo = mid
            else:
                hi = mid
        edges.append((lo+hi)/2)
    return edges


def check_all():
    start = time.monotonic()
    cases = [evaluate(case, lt, tag) for case in CASES for lt in (False, True) for tag in ('start', 'mid', 'end')]
    rows = [row for case in cases for row in case['rows']]
    a, b, cameras = scene()
    events = []
    for lt in (False, True):
        for camera, target in zip(cameras, (b, a)):
            # Observed image event = >=1% of isolated source's total exposure flux.
            frames = [i for i in range(141) if image(camera, target, i/FPS, lt)[1] >= 0.01]
            edges = reference_events(camera, target, lt)
            errors = [abs(frames[0]/FPS-edges[0]), abs(frames[-1]/FPS-edges[1])]
            events.append(dict(observer_id=camera.observer_id, light_time=lt, first_frame=frames[0],
                               last_frame=frames[-1], reference_edges_s=edges, errors_s=errors))
    geometries, decisions = distinct(rows, 'geometry'), distinct(rows, 'decision')
    max_angle = max(r['direction_error_arcsec'] for r in rows)
    max_pixel = max(r['image_error_px'] for r in rows)
    max_event = max(e for x in events for e in x['errors_s'])
    checks = dict(all_60_directions=len(rows) == 60, direction=max_angle <= 0.01,
                  image=max_pixel <= 1, events=max_event <= 1/FPS,
                  # a clear view must be recognised: answering "not known" to everything does not pass
                  only_in_gate=all(r['result']['status'] == ({'missing': 'unmatched', 'ambiguous': 'uncertain'}
                                   .get(c['case'], 'matched') if r['satellite_id'] == 'A' else 'matched')
                                   and r['score']['only_in_gate'] != 'wrong' for c in cases for r in c['rows']),
                  unique_sources=all(len({r['observer_id'] for r in c['rows']}) == 2 for c in cases),
                  light_time_fault_caught=max(r['omitted_light_time_arcsec'] for r in rows) > 0.01,
                  exposure_tag_fault_caught=max(r['unconverted_tag_arcsec'] for r in rows) > 0.01,
                  pointing_fault_caught=min(r['wrong_axis_arcsec'] for r in rows) > 0.01)
    # Data-independent robustness: catalogue ordering cannot choose a name in ambiguity.
    camera, target = cameras[0], b
    p = predicted(camera, target, 6, True)
    d = Detection(camera.observer_id, camera.satellite_id, 6, 'mid', EXPOSURE, unproject(camera, p), p)
    variants = [[('B', b), ('C', b)], [('C', b), ('B', b)]]
    checks['permutation_abstains'] = all(ground(d, camera, v, True)['status'] == 'uncertain' for v in variants)
    # Hostile identity names are input, not a route to the scoring sidecar.
    checks['renamed_catalogue'] = ground(d, camera, [('opaque-17', b)], True)['gated'] == 'opaque-17'
    checks['swapped_pixels_caught'] = math.dist(tuple(reversed(p)), predicted(camera, target, 6, True, True)) > 1
    return dict(schema='bastion.mutual-prototype/2', label='project-validated', checks=checks,
                metrics=dict(direction_max_arcsec=max_angle, image_max_px=max_pixel,
                             event_max_s=max_event, frame_interval_s=1/FPS,
                             geometries=len(geometries), decisions=len(decisions),
                             **{rule: {name: sum(r['score'][rule] == name for r in decisions)
                                       for name in ('right', 'wrong', 'undecided')}
                                for rule in ('nearest', 'nearest_in_gate', 'only_in_gate')}),
                hand=hand_values(), examples=examples(),
                events=events, cases=cases, wall_s=time.monotonic()-start)


def check_html(report):
    """Run the offline page's pure engine with Node; no browser/server/install."""
    page = Path(__file__).with_name('index.html').read_text(encoding='utf-8')
    engine = page.split('<script id="engine">', 1)[1].split('</script>', 1)[0]
    code = engine + '\nconsole.log(JSON.stringify({cases:Engine.runAll(),examples:Engine.examples(),hand:Engine.handValues(),counts:Engine.counts()}));'
    result = subprocess.run(['node', '-'], input=code, capture_output=True, text=True, encoding='utf-8', check=True, timeout=20)
    web = json.loads(result.stdout)
    pairs = list(zip(report['cases'] + report['examples'], web['cases'] + web['examples'], strict=True))
    for py, js in pairs:
        for a, b in zip(py['rows'], js['rows'], strict=True):
            if {k: v for k, v in a['result'].items() if k != 'residuals'} != {
                    k: v for k, v in b['result'].items() if k != 'residuals'} or a['score'] != b['score']:
                raise AssertionError(f"HTML identity result differs: {py['case']}")
            if any(abs(x['arcsec'] - y['arcsec']) > 1e-5 for x, y in
                   zip(a['result']['residuals'], b['result']['residuals'], strict=True)):
                raise AssertionError('HTML candidate angle differs')
            if math.dist(a['pixel'], b['pixel']) > 1e-8 or abs(a['direction_error_arcsec'] - b['direction_error_arcsec']) > 1e-5:
                raise AssertionError('HTML numeric result differs')
    if set(web['hand']) != set(report['hand']):
        raise AssertionError('HTML hand-checked values are not the same set')
    for name, value in report['hand'].items():
        if abs(web['hand'][name] - value) > 1e-9:
            raise AssertionError(f'HTML hand-checked value differs: {name}')
    for name in ('geometries', 'decisions', 'nearest', 'nearest_in_gate', 'only_in_gate'):
        if web['counts'][name] != report['metrics'][name]:
            raise AssertionError(f'HTML count differs: {name}')
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='run the bounded prototype experiment')
    parser.add_argument('--check-html', action='store_true', help='also verify the offline JavaScript engine with Node')
    parser.add_argument('--report', type=Path, help='write outside the repository, e.g. system temp')
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    print('原型檢查 0%：少量完美資料，單程序；不啟動正式模擬。', flush=True)
    report = check_all()
    if args.check_html:
        report['checks']['offline_html_parity'] = check_html(report)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(dict(checks=report['checks'], metrics=report['metrics'], wall_s=report['wall_s']), ensure_ascii=False, indent=2))
    print('原型檢查 100%：' + ('通過' if all(report['checks'].values()) else '未通過'), flush=True)
    return 0 if all(report['checks'].values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
