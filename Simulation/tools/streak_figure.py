"""The two pictures of docs/research/streak-conditions-2026.md. Pillow only; needs a Chinese font of Windows.

    python -B Simulation/tools/streak_conditions.py --worlds <folder> --figure conditions.png       chart
    python -B Simulation/tools/streak_figure.py --view <folder of build_streak_view.py> --output pictures.png
"""
import argparse
import base64
import io
import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SCALE = 2                       # drawn larger and reduced, for smooth lines
INK, MUTED, GRID, SURFACE = '#191919', '#666666', '#dddddd', '#ffffff'
SPEEDS = {'5': '#84b9f3', '10': '#257de0', '15': '#0e3d7e'}     # km/s, one hue from light to dark
BANDS = dict(line='#e4e4e4', elongated='#f3f3f3', point='#ffffff')
NAMES = dict(star_tracker='舊款', star_tracker_new='新款')
KINDS = dict(line='明顯的線', elongated='拉長的點', point='點')


def font(size, bold=False):
    return ImageFont.truetype(f'C:/Windows/Fonts/{"msjhbd" if bold else "msjh"}.ttc', size)


class Panel:
    """One chart with two logarithmic axes."""

    def __init__(self, draw, box, x, y, title, x_name, y_name, x_ticks, y_ticks):
        self.d, self.box, self.x, self.y = draw, box, x, y; a, b, c, e = box; k = SCALE; small = font(15*k); self.ticks = x_ticks, y_ticks
        draw.text((a, b - 56*k), title, INK, font(19*k, True)); draw.text((a, b - 27*k), y_name, MUTED, small); draw.text((c, e + 28*k), x_name, MUTED, small, anchor='ra')
        for v in y_ticks:
            draw.text((a - 8*k, self.at(x[0], v)[1]), f'{v:g}', MUTED, small, anchor='rm')
        for v in x_ticks:
            draw.text((self.at(v, y[0])[0], e + 6*k), f'{v:g}', MUTED, small, anchor='ma')

    def at(self, x, y):
        a, b, c, e = self.box; share = lambda v, r: math.log(v/r[0])/math.log(r[1]/r[0]); return a + (c - a)*share(x, self.x), e - (e - b)*share(y, self.y)  # noqa: E731

    def grid(self):
        for v in self.ticks[1]:
            self.d.line([self.at(self.x[0], v), self.at(self.x[1], v)], GRID, SCALE)
        for v in self.ticks[0]:
            self.d.line([self.at(v, self.y[0]), self.at(v, self.y[1])], GRID, SCALE)

    def band(self, low, high, color):
        low, high = max(low, self.y[0]), min(high, self.y[1]); a, b = self.at(self.x[0], high), self.at(self.x[1], low); self.d.rectangle([*a, *b], color)

    def line(self, f, color):
        """A power law, straight in this chart, cut at the edges of the panel."""
        n = 400; p = [(x, f(x)) for x in (self.x[0]*(self.x[1]/self.x[0])**(i/n) for i in range(n + 1))]; p = [self.at(*q) for q in p if self.y[0] <= q[1] <= self.y[1]]
        self.d.line(p, color, 5, joint='curve'); return p


def draw(path, report):
    k = SCALE; width, height = 1240*k, 1060*k; im = Image.new('RGB', (width, height), SURFACE); d = ImageDraw.Draw(im); small = font(15*k)
    d.text((40*k, 18*k), '什麼條件下，一次曝光會把目標拖成線', INK, font(26*k, True)); x = 40*k
    d.text((x, 62*k), '橫越視線的相對速度', MUTED, small); x += 160*k
    for v, color in SPEEDS.items():
        d.line([x, 73*k, x + 30*k, 73*k], color, 3*k); d.text((x + 38*k, 62*k), f'{v} 公里／秒', INK, small); x += 150*k
    x = 40*k; d.text((x, 578*k), '相對速度 15 公里／秒時，距離在線以下就會：', MUTED, small); x += 340*k
    for text, color in (('拉長', SPEEDS['10']), ('變成明顯的線', SPEEDS['15'])):
        d.line([x, 589*k, x + 30*k, 589*k], color, 3*k); d.text((x + 38*k, 578*k), text, INK, small); x += 110*k
    for i, c in enumerate(report['conditions']):
        left, name = (90 + i*610)*k, NAMES[c['camera']]; w, l = c['elongated_px'], c['line_px']; q = c['focal_px']
        p = Panel(d, (left, 165*k, left + 500*k, 500*k), (50, 5000), (.05, 50), f'{name}：每像素 {c["pixel_arcsec"]:.3g} 角秒，曝光 {1000*c["exposure_s"]:g} 毫秒', '距離（公里）', '單幀光跡長度（像素）', (50, 100, 200, 500, 1000, 2000, 5000), (.1, 1, 10))
        for kind, low, high in (('point', 0, w), ('elongated', w, l), ('line', l, 1e9)):
            p.band(low, high, BANDS[kind])
        p.grid()
        for v, color in SPEEDS.items():
            p.line(lambda r, v=v: float(v)/r*c['exposure_s']*q, color)
        share = report.get('occurrence', {}).get(c['camera'], {}).get('one frame, against the turning camera')
        for kind, y in (('line', 25), ('elongated', math.sqrt(w*l)), ('point', .075)):
            pct = share and share[kind + '_pct']; text = KINDS[kind] + (f'：開發世界的 {pct:.2f}%' if pct else '：開發世界不到 0.01%' if share else '')
            right = kind != 'point' and float(5e3)/200e3*c['exposure_s']*q < l; edge = 5000 if right or kind == 'line' else 50; at = p.at(edge, y)  # the side where the lines do not run through this band
            d.text((at[0] + (-8*k if edge > 50 else 8*k), at[1]), text, INK, small, anchor='rm' if edge > 50 else 'lm')
        p = Panel(d, (left, 690*k, left + 500*k, 970*k), (1, 1000), (50, 20000), f'{name}：曝光越久，越遠的目標也會成線', '曝光時間（毫秒）', '距離（公里）', (1, 10, 100, 1000), (100, 1000, 10000)); p.grid()
        for limit, color in ((w, SPEEDS['10']), (l, SPEEDS['15'])):
            p.line(lambda ms, limit=limit: 15*ms/1000*q/limit, color)
        now = c['exposure_s']*1000; a, b = p.at(now, 50), p.at(now, 20000)
        for y in range(int(b[1]), int(a[1]), 12*k):
            d.line([a[0], y, a[0], y + 6*k], MUTED, k)
        d.text((a[0] - 6*k, b[1] + 14*k), f'現在 {now:g} 毫秒', INK, small, anchor='rm')
    d.text((40*k, 1028*k), '分界：光斑半高寬 1.78 像素的 1 倍與 2 倍。光斑寬是假設（論文沒有公開）。比例取自第 2 版設計世界，種子 1–3，共 855,315 次。', MUTED, small)
    im.resize((width//k, height//k), Image.LANCZOS).quantize(128).save(path, optimize=True)


def pictures(folder, path):
    """Single frame, and both sums, of the four passes in the folder; the pictures themselves are not changed."""
    x = json.loads((folder/'streaks.json').read_text(encoding='utf-8')); w, h = x['width'], x['height']; row = h + 34; im = Image.new('RGB', (3*w + 20, 40 + len(x['cases'])*row), SURFACE); d = ImageDraw.Draw(im)
    for k, text in enumerate(('單幀', '疊加，相機固定（星星也拖長）', '疊加，對準星星（只有目標拖長）')):
        d.text((k*(w + 10), 8), text, INK, font(18, True))
    for i, c in enumerate(x['cases']):
        r = c['rows'][c['middle']]; y = 40 + i*row
        for k, kind in enumerate(('single', 'fixed', 'stars')):
            im.paste(Image.open(io.BytesIO(base64.b64decode(c['images'][kind][c['middle'] if kind == 'single' else -1]))), (k*(w + 10), y))
        d.text((0, y + h + 4), f'{NAMES[c["camera"]]}　距離 {r["range_km"]:.0f} 公里　橫越視線 {r["across_km_s"]:.1f} 公里／秒　曝光 {1000*c["exposure_s"]:g} 毫秒　單幀光跡 {r["streak_px"]:.2f} 像素　疊加 {c["frames"]} 幀，每 {c["period_s"]:g} 秒 1 幀', INK, font(16))
    im.quantize(128).save(path, optimize=True)


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter); a.add_argument('--view', type=Path, required=True); a.add_argument('--output', type=Path, required=True); a = a.parse_args(); pictures(a.view, a.output)


if __name__ == '__main__':
    main()
