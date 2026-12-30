"""THROW-AWAY prototype (#159): one HTML file that replays a recorded run without a server.
    python -B build_page.py <recording.json> <out.html>
    python -B build_page.py --layout-test <satellites> <on the phone> <out.html>    every picture and number made up, to look at the layout
"""
import base64
import io
import json
import math
from pathlib import Path
import random
import sys

HERE = Path(__file__).resolve().parent


def build(data, out):
    page = (HERE/'page.html').read_text(encoding='utf-8').replace('/*RECORDING*/null', data.replace('</', '<\\/'), 1)
    Path(out).write_text(page, encoding='utf-8'); print(f'{out}: {len(page)/1e6:.1f} MB')


def made_up(n, phones):
    """Events in the engine's format. Nothing here is computed or measured."""
    from PIL import Image, ImageDraw
    rnd = random.Random(0)

    def picture(k, target):
        im = Image.new('L', (640, 480), 2); g = ImageDraw.Draw(im)
        for _ in range(60):
            g.point((rnd.randrange(640), rnd.randrange(480)), fill=rnd.randrange(20, 120))
        g.text((12, 12), f'MADE-UP PICTURE / satellite {k + 1}', fill=90)
        if target:
            g.ellipse((target[0]/2 - 2, target[1]/2 - 2, target[0]/2 + 2, target[1]/2 + 2), fill=200)
        f = io.BytesIO(); im.save(f, 'JPEG', quality=70); return base64.b64encode(f.getvalue()).decode()

    def circle(i, a, radius=7200.):
        inc, node = 0.4 + 0.23*(i % 7), 0.9*i
        x, y, z = radius*math.cos(a), radius*math.sin(a)*math.cos(inc), radius*math.sin(a)*math.sin(inc)
        return [round(x*math.cos(node) - y*math.sin(node)), round(x*math.sin(node) + y*math.cos(node)), round(z)]

    end, objects = 6*3600, 14

    def table(t, version, wrong, updates):
        rows = [dict(id=f'{i + 1:02d}', prepared=i < 5, passes=3 + i % 4, per=[1, 2], sure=i % 4 > 0, r95=25. + 37*i, error=12. + 21*i, born=600*i, history=[],
                     chain=[[max(0, t - 900*j - 60*i), (i + j) % n, int(i < 5)] for j in (2, 1, 0)], ring=[circle(i + 3, a*math.pi/36, 7600) for a in range(73)], at=circle(i + 3, i, 7600)) for i in range(objects)]
        return dict(acc=dict(t=t, n=objects, good=sum(r['error'] <= 100 for r in rows), r95=120. - version, error=30. + version), version=version, orbits=rows,
                    waiting=[dict(t=t - 300*j, camera=j % n, prepared=0) for j in range(6)], log=dict(updates=updates, ambiguous=0, dropped=0, wrong=wrong), passes=60 + version,
                    live_updates=updates - 3, live_wrong=wrong, live_new=0)

    def tick(t, seeing, **more):
        cameras = []
        for k in range(n):
            u, v = 300 + 90*(k % 5), 250 + 70*(k % 6)
            on = k in seeing
            cameras.append(dict(image=picture(k, (u, v) if on else None), spots=[[u, v]] if on else [], stars=60, expected=[['03', u, v]] if on and k % 2 == 0 else [],
                                tracks=[dict(n=20, seconds=20, line=[[u - 260 + 26*j, v + 90 - 9*j] for j in range(11)])] if on else [], ms={}))
        return dict(type='tick', t=t, speed=None, behind=None, cameras=cameras, satellites=[circle(k, 2*math.pi*k/n + t/900) for k in range(n)],
                    axis=[[round(-c/7200, 3) for c in circle(k, 2*math.pi*k/n + t/900 + 0.5)] for k in range(n)], places=[], said=[], table=None, **more)

    def idle(e):                      # the last satellite has no picture at this moment
        if n > 2:
            e['cameras'][n - 1] = dict(image=None, spots=[], stars=0, tracks=[], ms={}, expected=[])
        return e
    seen = {0, min(n - 1, 3)} if n > 2 else {1}
    k = min(n - 1, 3)
    wrong = dict(t=16000, kind='update', text='（假資料）一次更新', step=dict(result='update', camera=k, seconds=40, waiting=6, id='02', passes=4, before=104., after=79., wrong=True))
    events = [dict(type='start', span=[0, end], prepared=dict(until=3600, passes=30, orbits=5), size=[1280, 960], pair=[], runs_on=['模擬手機']*phones + ['電腦']*(n - phones)),
              dict(type='catalogue', t=15000, table=table(15000, 1, 0, 3), said=[]),
              idle(tick(15900, seen)), tick(15960, seen),
              dict(type='catalogue', t=16000, table=table(16000, 2, 1, 4), said=[wrong]),
              tick(17000, {n - 1, n - 2} if n > 3 else {n - 1}),
              dict(type='end', t=end, table=table(end, 3, 1, 9), times={}, stopped=False, pictures_ended=True, said=[])]
    for i, e in enumerate(events):
        e['wall'] = float(i)
    return dict(test=True, recorded='', events=events)


def main(*args):
    if args[0] == '--layout-test':
        n, phones, out = int(args[1]), int(args[2]), args[3]
        build(json.dumps(made_up(n, phones), ensure_ascii=False), out)
    else:
        recording, out = args
        build(Path(recording).read_text(encoding='utf-8'), out)


if __name__ == '__main__':
    main(*sys.argv[1:])
