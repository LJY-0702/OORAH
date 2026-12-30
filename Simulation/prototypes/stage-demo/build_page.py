"""Throwaway step-05 projector prototype. Only writes outputs/proto-od/stage-demo.html."""
from pathlib import Path
import collections
import importlib.util
import json
import re
import numpy as np

HERE = Path(__file__).resolve().parent
SIM = HERE.parents[1]
OUT = SIM / 'outputs'
READ = set()

def load(path):
    READ.add(str(path))
    return json.loads(path.read_text(encoding='utf-8'))

def main():
    runs = {str(n): load(OUT / f'proto-od/noise-{n}.json') for n in (0, 1, 10, 50)}
    oracle = {str(n): load(OUT / f'proto-od/oracle-{n}.json') for n in (0, 1, 10, 50)}
    event_path = OUT / 'proto-ideal-6h/events.jsonl'
    READ.add(str(event_path))
    events = [json.loads(s) for s in event_path.read_text(encoding='utf-8').splitlines() if s.strip()]
    by = collections.defaultdict(list)
    for e in events:
        if e['first_visible_frame'] < 216000:
            by[e['observer']].append(e)
    def score(o):
        ev = by[o]
        good = sum(3 <= (min(e['last_visible_frame'] + 1, 216000) - e['first_visible_frame']) / 30 <= 60 for e in ev)
        return (len(ev) >= 3 and good / len(ev) > .5, good, good / len(ev), len(ev), -o)
    phone = max(by, key=score)
    good = score(phone)[1]
    scenario = load(OUT / 'population-five-day-autonomous-v5-20261015/scenario.json')
    phone_name = scenario['observers'][phone]['observer_id']
    reason = f'{len(by[phone])} 個事件中 {good} 個長度為 3–60 秒；先限至少 3 個且過半合適，再依合適事件數、比例、總數排序，同分取較小索引。'
    print(f'Phone: observer {phone} / {phone_name}: {reason}')
    measurements = []
    for path in sorted((OUT / 'proto-ideal-6h/ideal').glob('l1-*.npz')):
        READ.add(str(path))
        truth_path = path.with_name(path.name.replace('l1-', 'truth-'))
        READ.add(str(truth_path))
        with np.load(path) as z, np.load(truth_path) as truth:  # the page labels targets for display only
            assert np.array_equal(z['measurement_id'], truth['measurement_id'])
            mask = (z['observer'] == phone) & (z['frame'] < 216000)
            measurements.extend(zip(z['frame'][mask].tolist(), z['u_px'][mask].tolist(), z['v_px'][mask].tolist(), truth['instance_id'][mask].tolist()))
    # Keep 5 samples/s and both event endpoints, including simultaneous targets.
    endpoints = {e[k] for e in by[phone] for k in ('first_visible_frame', 'last_visible_frame')}
    measurements = [[int(f), round(u, 3), round(v, 3), int(i)] for f, u, v, i in sorted(measurements) if f % 6 == 0 or f in endpoints]
    reader_path = SIM / 'blocks/trajectory_reader.py'
    READ.add(str(reader_path))
    spec = importlib.util.spec_from_file_location('stage_trajectory', reader_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    trajectory_path = OUT / 'population-five-day-autonomous-v5-20261015/native/trajectory.bin'
    READ.add(str(trajectory_path))
    reader = module.TrajectoryReader(trajectory_path)
    times = np.arange(0, 7201, 30)
    entities = np.arange(len(scenario['objects']) + len(scenario['observers']))
    positions, _ = reader.sample(times[:, None], entities[None, :])
    reader.close()
    # Kilometres, rounded only for the schematic globe; result errors stay exact.
    positions = np.round(positions / 1000, 1).tolist()
    thresholds = [
        ['pos_err_m', '位置', '公尺', 100],
        ['vel_err_m_s', '速度', '公尺／秒', .1],
        ['sma_err_m', '半長軸', '公尺', 100],
        ['ecc_err', '離心率', '無單位', .0001],
        ['inc_err_deg', '傾角', '度', .01],
        ['raan_err_deg', '升交點赤經', '度', .01],
        ['arg_lat_err_deg', '緯度幅角', '度', .01],
        ['pos_3h_err_m', '三小時預測位置', '公尺', 1000],
    ]
    data = dict(runs=runs, oracle=oracle, phone=phone, phoneName=phone_name, reason=reason,
                events=[dict(start=e['first_visible_frame']/30, end=min((e['last_visible_frame']+1)/30,7200), target=e['instance_id']) for e in sorted(by[phone], key=lambda e:e['first_visible_frame'])],
                measurements=measurements, positions=positions, positionStep=30, nTargets=len(scenario['objects']),
                nObservers=len(scenario['observers']), epoch=scenario['epoch_utc'], thresholds=thresholds)
    encoded = json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).replace('</', '<\\/')
    template_path = HERE / 'page_template.html'
    READ.add(str(template_path))
    template = template_path.read_text(encoding='utf-8')
    assert template.count('__STAGE_DATA__') == 1
    page = template.replace('__STAGE_DATA__', encoded)
    assert not re.search(r'https?://', page, re.I)
    embedded = re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1)
    parsed = json.loads(embedded)
    print('noise | pass / eligible | share')
    for n, run in parsed['runs'].items():
        assert len(run['objects']) == run['found']
        passed = sum(all(isinstance(obj.get(k), (int,float)) and np.isfinite(obj[k]) and abs(obj[k]) <= limit for k, _, _, limit in thresholds) for obj in run['objects'])
        print(f'{n:>5} | {passed:>2} / {run["eligible"]} | {100*passed/run["eligible"]:.2f}%')
    target = OUT / 'proto-od/stage-demo.html'  # generated: outputs stay out of git
    target.write_text(page, encoding='utf-8')
    assert target.stat().st_size < 6_000_000
    print(f'100%: {target.name}, {target.stat().st_size:,} bytes; embedded JSON valid; no network URLs; {len(READ)} input files read')

if __name__ == '__main__':
    main()
