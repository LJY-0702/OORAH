"""The pictures of make_report_pack.py: marked images, clip frames, charts, orbits. Pillow only; it is given numbers and decides nothing.

Every mark has its own shape beside its colour, so the pictures can be read in black and white. Text is Traditional Chinese.
"""
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

INK, MUTED, GRID, AXIS, SURFACE = '#191919', '#666666', '#e7e7e7', '#c2c2c2', '#ffffff'
BLUE, ORANGE, AQUA, GOOD, BAD = '#257de0', '#f47230', '#00b894', '#0aac23', '#dc3c3d'
FONTS = ('C:/Windows/Fonts/msjh{}.ttc', '/usr/share/fonts/opentype/noto/NotoSansCJK-{}.ttc')
# kind of mark: (name in the legend, colour on the dark image)
MARKS = dict(found=('找到的目標', '#53e06a'), missed=('漏掉的目標（沒有比相機極限暗，但沒找到）', '#ff5d5d'), dim=('比相機極限更暗的目標，看不到不算漏', '#b8b8b8'),
             false=('假警報（那裡沒有目標）', '#ffb040'), star=('認出是星星，已去除', '#6fb4ff'), fixed=('不動但不在星表裡的光點，不使用', '#d59bff'),
             moon=('月球的位置（表面沒有畫）', '#ffe27a'))


def font(size, bold=False):
    for path in (FONTS[0].format('bd' if bold else ''), FONTS[1].format('Bold' if bold else 'Regular')):
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def has_chinese_font():
    return isinstance(font(12), ImageFont.FreeTypeFont) and any(Path(p.format(x)).is_file() for p, x in zip(FONTS, ('', 'Regular')))


def wrap(draw, text, face, width):
    """Lines no wider than this; Chinese text may be cut after any character, a number or an English word may not."""
    lines, line, k = [], '', 0
    while k < len(text):
        end = k + 1
        while text[k].isascii() and text[k] != ' ' and end < len(text) and text[end].isascii() and text[end] != ' ':
            end += 1
        word = text[k:end]; k = end
        if line and (word[0] not in '，。、；：）」' and draw.textlength(line + word, face) > width):
            lines.append(line); line = word.lstrip()
        else:
            line += word
    return [*lines, line]


def paragraph(draw, xy, text, face, color, width, step):
    x, y = xy
    for line in wrap(draw, text, face, width):
        draw.text((x, y), line, color, face); y += step
    return y


def mark(draw, kind, x, y, r, width=2):
    color = MARKS[kind][1]
    if kind in ('found', 'star', 'moon'):
        draw.ellipse([x - r, y - r, x + r, y + r], outline=color, width=width)
    elif kind == 'missed':
        draw.rectangle([x - r, y - r, x + r, y + r], outline=color, width=width); draw.line([x - r, y - r, x + r, y + r], color, width)
    elif kind == 'dim':
        draw.rectangle([x - r, y - r, x + r, y + r], outline=color, width=width)
    elif kind == 'false':
        draw.polygon([(x, y - r * 1.3), (x + r * 1.3, y), (x, y + r * 1.3), (x - r * 1.3, y)], outline=color, width=width)
    else:
        draw.polygon([(x, y - r * 1.2), (x + r * 1.1, y + r * 0.8), (x - r * 1.1, y + r * 0.8)], outline=color, width=width)


RADIUS = dict(found=15, missed=15, dim=13, false=13, star=6, fixed=9)


def outlined(draw, xy, text, color, face, anchor='lm'):
    draw.text(xy, text, color, face, anchor=anchor, stroke_width=3, stroke_fill='#000000')


def visible(electrons, noise):
    """8-bit grey of a whole image for the eye: every pixel takes the brightest value of its 3 x 3 neighbours, so that a spot of two pixels can be seen on a slide;
    dark sky keeps a trace of the noise. Not for measurement."""
    x = np.pad(electrons / noise, 1, mode='edge'); h, w = electrons.shape; top = x[1:-1, 1:-1].copy()
    for dy in range(3):
        for dx in range(3):
            np.maximum(top, x[dy:dy + h, dx:dx + w], out=top)
    return np.rint(255 * np.clip(np.arcsinh(np.maximum(top - 1.5, 0) / 3) / math.asinh(60 / 3), 0, 1)).astype(np.uint8)


def linear(electrons, noise):
    """8-bit grey for the enlarged part, from 2 sigma below the background to 12 above: noise stays visible, unlike in the full image."""
    return np.clip((electrons / noise + 2) / 14 * 255, 0, 255).astype(np.uint8)


def enlarged(electrons, noise, centre, size, scale, marks=()):
    """A square of the image around `centre`, every pixel a square of scale x scale."""
    h, w = electrons.shape; x0, y0 = int(np.clip(centre[0] - size / 2, 0, w - size)), int(np.clip(centre[1] - size / 2, 0, h - size))
    im = Image.fromarray(linear(electrons[y0:y0 + size, x0:x0 + size], noise)).resize((size * scale,) * 2, Image.Resampling.NEAREST).convert('RGB'); d = ImageDraw.Draw(im)
    for kind, x, y, _ in marks:
        x, y = (x - x0) * scale, (y - y0) * scale
        if kind != 'moon' and -20 < x < size * scale + 20 and -20 < y < size * scale + 20:
            mark(d, kind, x, y, dict(star=3, fixed=3).get(kind, 5) * scale, 3)
    return im, (x0, y0, x0 + size, y0 + size)


def still(path, title, why, electrons, noise, marks, focus, facts, scale=6):
    """One picture: the whole image with marks on the left; enlarged parts, legend and facts on the right.
    marks: (kind, x, y, label) or ('moon', x, y, radius); focus: up to two places to enlarge, each `scale` times."""
    h, w = electrons.shape; side, top, pad = 420, 104, 20
    page = Image.new('RGB', (w + side + 3 * pad, top + max(h, 960) + 1000), SURFACE); d = ImageDraw.Draw(page)
    d.text((pad, 14), title, INK, font(32, True)); d.text((pad, 62), why, MUTED, font(21))
    im = Image.fromarray(visible(electrons, noise)).convert('RGB'); q = ImageDraw.Draw(im); face = font(19, True); size = min(288 // scale, h, w)
    boxes = [enlarged(electrons, noise, c, size, scale, marks if len(focus) > 1 or k else ()) for k, c in enumerate(focus[:2] if len(focus) > 1 else focus * 2)]
    for kind, x, y, label in sorted(marks, key=lambda m: m[0] != 'star'):       # stars first, so that they never cover a target
        r = label if kind == 'moon' else RADIUS[kind]; mark(q, kind, x, y, r, 1 if kind == 'star' else 2)
        if kind == 'moon':
            outlined(q, (min(max(x, 10), w - 240), min(max(y - r - 16, 14), h - 14)), '月球（表面沒有畫）', MARKS[kind][1], face)
        elif label:
            left = x > w - 260
            outlined(q, (x - r - 8 if left else x + r + 8, min(max(y, 14), h - 14)), label, MARKS[kind][1], face, 'rm' if left else 'lm')
    page.paste(im, (pad, top)); x, y = w + 2 * pad, top
    names = (f'放大 {scale} 倍：第一個目標', f'放大 {scale} 倍：第二個目標') if len(focus) > 1 else (f'放大 {scale} 倍：沒有標記', f'放大 {scale} 倍：同一處，加上標記')
    for (part, _), name in zip(boxes, names):
        d.text((x, y), name, INK, font(19, True)); page.paste(part, (x, y + 28)); y += 328
    for kind in dict.fromkeys(m[0] for m in marks):
        d.rectangle([x, y, x + 30, y + 28], '#191919'); mark(d, kind, x + 15, y + 14, 8 if kind != 'star' else 6)
        y = max(y + 34, paragraph(d, (x + 40, y + 2), MARKS[kind][0], font(18), INK, side - 44, 24) + 4)
    y += 6
    for line in facts:
        y = paragraph(d, (x, y), line, font(17), MUTED, side, 23) + 2
    page = page.crop((0, 0, page.width, max(y, top + h) + pad))
    page.save(path, optimize=True)


def clip_frame(path, electrons, noise, trail, at, hit, head, foot):
    """One frame of the clip. trail: places where M1 found the target so far; at: where the target is now."""
    h, w = electrons.shape; strip = 48; page = Image.new('RGB', (w, h + 2 * strip), '#191919'); page.paste(Image.fromarray(visible(electrons, noise)).convert('RGB'), (0, strip)); d = ImageDraw.Draw(page)
    trail = [p for p in trail if at is None or math.hypot(p[0] - at[0], p[1] - at[1]) > 16]       # the target itself stays free
    if len(trail) > 1:
        d.line([(x, y + strip) for x, y in trail], '#257de0', 3)
    for x, y in trail:
        d.ellipse([x - 2, y + strip - 2, x + 2, y + strip + 2], '#8cc4ff')
    if at is not None:
        mark(d, 'found' if hit else 'missed', at[0], at[1] + strip, 16)
        part, _ = enlarged(electrons, noise, at, 32, 8); left = at[0] > w / 2; box = (16 if left else w - 272, h + strip - 272)
        page.paste(part, box); d.rectangle([box[0] - 2, box[1] - 2, box[0] + 257, box[1] + 257], outline='#efefef', width=2); outlined(d, (box[0] + 6, box[1] - 18), '放大 8 倍', '#efefef', font(18))
    d.text((16, 24), head, '#efefef', font(22, True), anchor='lm'); d.text((16, h + strip + 24), foot, '#c8c8c8', font(19), anchor='lm')
    page.save(path, compress_level=1)


def _bar(d, x0, x1, y, thick, color):
    if x1 - x0 > 8:
        d.rounded_rectangle([x0, y - thick / 2, x1, y + thick / 2], 5, color); d.rectangle([x0, y - thick / 2, x0 + 6, y + thick / 2], color)
    elif x1 > x0:
        d.rectangle([x0, y - thick / 2, x1, y + thick / 2], color)


def _dashed(d, x, y0, y1):
    for y in range(int(y0), int(y1), 10):
        d.line([x, y, x, min(y + 6, y1)], INK, 3)


def results_chart(path, title, note, rows, basis):
    """rows: (name, share or None, needed share, what the share is made of). One bar each, with its own limit as a dashed line."""
    left, right, step, top = 420, 1290, 62, 150; page = Image.new('RGB', (1600, top + step * len(rows) + 90), SURFACE); d = ImageDraw.Draw(page); at = lambda v: left + (right - left) * v  # noqa: E731
    d.text((40, 28), title, INK, font(34, True)); d.text((40, 80), note, MUTED, font(21)); bottom = top + step * len(rows)
    for v in (0, 0.25, 0.5, 0.75, 1):
        d.line([at(v), top, at(v), bottom], GRID if v else AXIS, 1); d.text((at(v), bottom + 10), f'{100 * v:.0f}%', MUTED, font(19), anchor='ma')
    for k, (name, share, needed, detail) in enumerate(rows):
        y = top + step * (k + 0.5); d.text((left - 18, y), name, INK, font(22, k < 3), anchor='rm')
        if share is not None:
            _bar(d, left, at(share), y, 24, BLUE)
        _dashed(d, at(needed), y - 25, y + 25); ok = share is not None and share >= needed; face = font(22, True)
        d.ellipse([right + 22, y - 20, right + 36, y - 6], GOOD if ok else BAD); d.text((right + 44, y - 13), '達標' if ok else '未達標', INK, face, anchor='lm')
        d.text((right + 20, y + 13), detail, MUTED, font(18), anchor='lm')
    d.text((40, bottom + 48), f'藍色長條是這個世界的成績；虛線是{basis}（長條要碰到或超過虛線）。', MUTED, font(19)); page.save(path, optimize=True)


def table_picture(path, title, note, head, rows, foot):
    """rows: (name, needed text, [(value text, met)] one for each world). For shares that are all near the top, where bars would look alike."""
    step, top, width = 50, 200, 1600; page = Image.new('RGB', (width, top + step * len(rows) + 30 + 38 * len(foot) + 20), SURFACE); d = ImageDraw.Draw(page)
    d.text((40, 28), title, INK, font(38, True)); d.text((40, 86), note, MUTED, font(24)); at = [40, 500] + [760 + 280 * k for k in range(len(head))]
    for x, name in zip(at, ('項目', '門檻', *head)):
        d.text((x, top - 34), name, INK, font(26, True), anchor='lm')
    d.line([40, top - 8, width - 40, top - 8], AXIS, 2)
    for n, (name, needed, cells) in enumerate(rows):
        y = top + step * n + step / 2; d.text((at[0], y), name, INK, font(26), anchor='lm'); d.text((at[1], y), needed, MUTED, font(24), anchor='lm')
        for x, (value, met) in zip(at[2:], cells):
            d.ellipse([x, y - 8, x + 16, y + 8], GOOD if met else BAD); d.text((x + 28, y), f'{value}　{"達標" if met else "未達標"}', INK, font(26), anchor='lm')
        d.line([40, y + step / 2, width - 40, y + step / 2], GRID, 1)
    for k, line in enumerate(foot):
        d.text((40, top + step * len(rows) + 30 + 38 * k), line, INK, font(22))
    page.save(path, optimize=True)


def errors_chart(path, title, note, rows, foot=()):
    """rows: (name, unit text of the limit, errors / limit, text of the median). A dot for each object on one logarithmic axis: error as a share of its own limit."""
    left, right, step, top = 330, 1290, 84, 150; page = Image.new('RGB', (1600, top + step * len(rows) + 120 + 34 * len(foot)), SURFACE); d = ImageDraw.Draw(page); bottom = top + step * len(rows)
    values = np.concatenate([np.asarray(r[2], float) for r in rows] or [np.ones(1)]); values = values[values > 0]; low = min(-3, math.floor(math.log10(values.min()))) if len(values) else -3
    low = max(low, -7); high = max(1, math.ceil(math.log10(values.max()))) if len(values) else 1; at = lambda v: left + (right - left) * (np.clip(math.log10(max(v, 1e-30)), low, high) - low) / (high - low)  # noqa: E731
    d.text((40, 28), title, INK, font(34, True)); d.text((40, 80), note, MUTED, font(21))
    for e in range(low, high + 1):
        d.line([at(10.0**e), top, at(10.0**e), bottom], GRID, 1); name = f'{10.0**e:,.0f} 倍' if e >= 0 else f'1/{10**-e:,}'; d.text((at(10.0**e), bottom + 10), name, MUTED, font(18), anchor='ma')
    _dashed(d, at(1), top - 6, bottom); d.text((at(1), top - 10), '門檻', INK, font(20, True), anchor='mb'); rng = np.random.default_rng(0)
    for k, (name, limit, share, median) in enumerate(rows):
        y = top + step * (k + 0.5); d.text((left - 18, y - 12), name, INK, font(22), anchor='rm'); d.text((left - 18, y + 16), f'門檻 {limit}', MUTED, font(18), anchor='rm')
        share = np.sort(np.asarray(share, float))
        for v, dy in zip(share, rng.uniform(-20, 20, len(share))):       # spread up and down only so that dots do not hide each other
            x = at(v); d.ellipse([x - 7, y + dy - 7, x + 7, y + dy + 7], SURFACE); d.ellipse([x - 5, y + dy - 5, x + 5, y + dy + 5], BLUE if v <= 1 else BAD)
        if len(share):
            x = at(float(np.median(share))); d.line([x, y - 32, x, y + 32], SURFACE, 7); d.line([x, y - 32, x, y + 32], INK, 3)
        d.text((right + 22, y - 12), f'中位數 {median}', INK, font(20), anchor='lm'); d.text((right + 22, y + 16), f'{int((share <= 1).sum())}/{len(share)} 在門檻內', MUTED, font(18), anchor='lm')
    d.text((40, bottom + 50), '一個點是一個物體（上下散開只是避免重疊）；黑線是中位數；越左邊越準。橫軸每一格差 10 倍。', MUTED, font(19))
    d.text((40, bottom + 80), '紅點超過門檻。沒找到的物體沒有誤差，不在圖上，但在成績裡算不合格。', MUTED, font(19))
    for k, line in enumerate(foot):
        d.text((40, bottom + 120 + 34 * k), line, INK, font(21))
    page.save(path, optimize=True)


def orbits_picture(path, title, note, orbits, dots, radius_m, legend, size=1500):
    """orbits: (points (n, 3) in m, colour); dots: (points, colour). Seen from outside without perspective; behind the Earth is faint."""
    k = 2; top = 120; page = Image.new('RGB', (size * k, (size + top + 70) * k), SURFACE); d = ImageDraw.Draw(page); lon, lat = math.radians(35), math.radians(25)
    look = np.array([math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)]); right = np.array([-math.sin(lon), math.cos(lon), 0]); up = np.cross(look, right); view = np.stack([right, up, look], 1)
    far = max([radius_m * 1.1, *(float(np.linalg.norm(p @ view[:, :2], axis=1).max()) for p, _ in orbits)]); scale = size * k * 0.47 / far; cx, cy = size * k / 2, (top + size / 2) * k

    def flat(p):
        q = np.asarray(p, float) @ view; return np.stack([cx + scale * q[:, 0], cy - scale * q[:, 1]], 1), (q[:, 2] < 0) & (np.hypot(q[:, 0], q[:, 1]) < radius_m), q[:, 2] < 0

    def pale(color, share):
        return tuple(round(255 - (255 - int(color[i:i + 2], 16)) * share) for i in (1, 3, 5))
    drawn = [(*flat(p), c) for p, c in orbits]
    for xy, hidden, behind, c in drawn:
        for i in np.flatnonzero(behind[:-1] & ~hidden[:-1]):
            d.line([*xy[i], *xy[i + 1]], pale(c, 0.35), 2 * k)
    r = radius_m * scale; d.ellipse([cx - r, cy - r, cx + r, cy + r], '#dbe9f7', '#8fb3d6', 2 * k); a = np.linspace(0, 2 * math.pi, 361)
    rings = [np.stack([math.cos(b) * np.cos(a), math.cos(b) * np.sin(a), np.full(361, math.sin(b))], 1) for b in np.radians(range(-60, 61, 30))] + [np.stack([np.cos(a) * math.cos(b), np.cos(a) * math.sin(b), np.sin(a)], 1) for b in np.radians(range(0, 180, 30))]
    for ring in rings:
        xy, _, behind = flat(ring * radius_m)
        for i in np.flatnonzero(~behind[:-1] & ~behind[1:]):
            d.line([*xy[i], *xy[i + 1]], '#b9d1e8', k)
    for xy, _, behind, c in drawn:
        for i in np.flatnonzero(~behind[:-1]):
            d.line([*xy[i], *xy[i + 1]], pale(c, 0.8), 2 * k)
    for p, c in dots:
        xy, hidden, _ = flat(p)
        for x, y in xy[~hidden]:
            d.ellipse([x - 5 * k, y - 5 * k, x + 5 * k, y + 5 * k], c, SURFACE, k)
    page = page.resize((size, size + top + 70), Image.Resampling.LANCZOS); d = ImageDraw.Draw(page); d.text((36, 22), title, INK, font(34, True)); d.text((36, 74), note, MUTED, font(21)); x = 36
    for shape, color, name in legend:
        y = size + top + 34
        d.line([x, y, x + 34, y], color, 4) if shape == 'line' else d.ellipse([x + 11, y - 6, x + 23, y + 6], color)
        d.text((x + 44, y), name, INK, font(20), anchor='lm'); x += 70 + d.textlength(name, font(20))
    bar = 5e6 * scale / k; d.line([size - 40 - bar, size + top + 44, size - 40, size + top + 44], INK, 3); d.text((size - 40 - bar / 2, size + top + 38), '5,000 公里', INK, font(18), anchor='mb'); page.save(path, optimize=True)
