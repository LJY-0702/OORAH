"""The streak view of the page: pictures made by tools/build_streak_view.py, and every text about them.

The pictures are light of the camera model at the simulated positions. The page adds only the corners of a frame around the target in the
single picture, from the simulated position and named as such; the sum has nothing drawn on it.
"""
import json
import math
from pathlib import Path

from adapter.provenance import sha256_file

SCHEMA = 'bastion.streak-view/1'
CAMERA = {'star_tracker': '舊款相機', 'star_tracker_new': '新款相機'}
CASE = {'typical': '一般的通過', 'line': '近距離的通過'}
KIND = {'point': '點', 'elongated': '拉長的點', 'line': '明顯的線'}
MODES = {'fixed': ('相機固定', '直接相加：相機在轉，所以星星也會拖長'), 'stars': ('對準星星', '先扣掉相機的轉動再相加：星星不動，只有目標留下光跡')}
NOTE = '影像由相機模型依模擬的正確位置算出，不是演算法的偵測結果，也不是真實照片。左圖的橘色框角標出目標，取自模擬的正確位置；右圖沒有另外畫任何線。沒有加雜訊，真實影像會有顆粒'


def _number(x):
    return f'{x:.0f}' if x >= 100 else f'{x:.1f}' if x >= 10 else f'{x:.2f}'


def load(folder, scenario):
    """dict(width, height, modes, note, cases) for the page. ValueError when the pictures were made from another world."""
    x = json.loads((Path(folder)/'streaks.json').read_text(encoding='utf-8'))
    if x['schema'] != SCHEMA:
        raise ValueError(f'光跡影像的格式不對：{x["schema"]}')
    if x['scenario_sha256'] != sha256_file(scenario):
        raise ValueError('光跡影像是用別的世界做的，請用同一個世界重新產生')
    return dict(width=x['width'], height=x['height'], modes=[dict(id=k, name=a, text=b) for k, (a, b) in MODES.items()], note=NOTE, cases=[_case(c) for c in x['cases']])


def _case(c):
    count, exposure = c['frames'], f'{1000*c["exposure_s"]:g} 毫秒'
    if any(len(c['images'][k]) != count for k in ('single', *MODES)) or len(c['rows']) != count or any(len(c['paths'][k]) != count for k in MODES):
        raise ValueError('光跡影像的幀數不一致')
    step = {mode: sum(math.dist(a, b) for a, b in zip(c['paths'][mode], c['paths'][mode][1:]))/max(1, count - 1) for mode in MODES}
    length = {mode: math.dist(c['paths'][mode][0], c['paths'][mode][-1]) for mode in MODES}  # the camera's turn makes the two differ
    rows = [f'距離 {_number(r["range_km"])} 公里　橫越視線的相對速度 {_number(r["across_km_s"])} 公里／秒　單幀光跡 {_number(r["streak_px"])} 像素' for r in c['rows']]
    assumed = '　單幀的更新率論文沒有公開，這裡假設每次更新只取 1 幀' if c['camera'] == 'star_tracker_new' else ''
    return dict(name=f'{CAMERA.get(c["camera"], c["camera"])}｜{CASE[c["case"]]}', frames=count, images=c['images'], target=c['paths']['fixed'], rows=rows,
                single=f'單幀：曝光 {exposure}', sum=f'疊加的影像，不是一張照片：每 {c["period_s"]:g} 秒取 1 幀，每幀曝光 {exposure}',
                progress=[[f'第 {k + 1} 幀，共 {count} 幀', f'已疊加 {k + 1} 幀，共 {count} 幀'] for k in range(count)],
                verdict={mode: f'單幀看起來是「{KIND[c["kind"]]}」：光斑本身寬 {_number(c["spot_width_px"])} 像素，相鄰兩幀平均相距 {_number(step[mode])} 像素' for mode in MODES},
                bow={mode: f'整段光跡長 {_number(length[mode])} 像素，中間偏離直線 {_number(c[f"bow_{mode}_px"])} 像素' + ('，看起來是直線' if c[f'bow_{mode}_px'] < c['spot_width_px'] else '，看得出彎曲') for mode in MODES},
                assumed=assumed.strip())
