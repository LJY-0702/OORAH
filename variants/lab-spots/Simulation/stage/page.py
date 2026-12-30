"""The projection page: every text with a number is made here, from the files of the current run, each time it is asked for.

page.html holds no result and no placeholder number; it only puts `texts` into the elements of the same id.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path

import numpy as np

from adapter.provenance import sha256_file
from od import data, orbit

PAGE = Path(__file__).with_name('page.html')
PARAMETERS = {'pos_err_m': ('位置', '公尺'), 'vel_err_m_s': ('速度', '公尺／秒'), 'sma_err_m': ('半長軸', '公尺'), 'ecc_err': ('離心率', ''),
              'inc_err_deg': ('傾角', '度'), 'raan_err_deg': ('升交點赤經', '度'), 'arg_lat_err_deg': ('緯度幅角', '度'),
              'pos_3h_err_m': ('三小時後位置', '公尺')}
NONE = '無'
JOINED = 2      # tracklets; an orbit from one is not a joined object (02 section 5)


def percent(x):
    """Rounded down, so that a value below a target never looks like the target."""
    return NONE if x is None else f'{np.floor(x * 1000 + 1e-9) / 10:.1f}%'


def number(x, unit=''):
    if x is None:
        return NONE
    if x and abs(x) < 1e-4:
        digits, power = f'{x:.1e}'.split('e')
        text = f'{digits}×10{str(int(power)).translate(str.maketrans("-0123456789", "⁻⁰¹²³⁴⁵⁶⁷⁸⁹"))}'
    else:
        text = f'{x:.0f}' if abs(x) >= 100 else f'{float(f"{x:.3g}"):.12f}'.rstrip('0').rstrip('.')
    return f'{text} {unit}'.rstrip()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def result(folder):
    """dict(texts, verdicts, rows) of a scored run. Raises ValueError when its files do not belong together."""
    stage, s = read(folder / 'stage.json'), read(folder / 'result' / 'score.json')
    if stage['run_id'] != folder.name:
        raise ValueError('stage.json 屬於另一次執行')
    scored = {x['file']: x['sha256'] for x in s['provenance']['inputs']}
    for name in ('catalogue.json', 'tracks.bin'):
        if scored.get(name) != sha256_file(folder / 'result' / name):
            raise ValueError(f'成績不是由現在這份 {name} 算出來的')
    eligible, target, met = s['eligible'], s['targets'], s['targets_met']
    passed = sum(not x['failed'] for x in s['objects'])
    pairs = s['pairs']['eligible']
    provisional = not (s['limits_status'] or '').startswith('final')      # anything else may still change
    texts = dict(
        big=percent(s['orbit_pass']), orbitGoal=f'{passed} / {eligible} 個目標，每項誤差都在門檻內（要求 {percent(target["orbit_pass"])}）',
        found=f'找到 {s["found"]} / {eligible} 個', foundGoal=f'找到率 {percent(s["found_rate"])}（要求 {percent(target["found_rate"])}）',
        precision=f'配對率 {percent(s["pair_precision"])}（要求 {percent(target["pair_precision"])}）',
        misses=f'合格目標漏掉的配對 {pairs["missed"]} / {pairs["total"]}',
        median=f'位置誤差中位數 {number(s["error_median"].get("pos_err_m"), "公尺")}（只算找到的）',
        eligibleNote=f'合格目標：出現 {read(folder / "scoring.json")["min_sightings"]} 次以上，共 {eligible} 個（要求至少 {target["eligible"]} 個）。沒找到的算不合格；誤差中位數只算找到的。',
        limitsNote='誤差門檻是暫定值，還沒有定案' if provisional else '誤差門檻已定案',
        source=_source(stage), rehearsal=_rehearsal(stage['rehearsal']))
    rows = [[*_limit(name, limit), f'{percent(s["parameter_pass"][name])}', number(s['error_median'][name]), s['parameter_pass'][name] is not None
             and s['parameter_pass'][name] >= target['parameter_pass']] for name, limit in s['limits'].items()]
    return dict(texts=texts, rows=rows, verdicts=dict(orbitGoal=met['orbit_pass'], foundGoal=met['found_rate'], precision=met['pair_precision'],
                                                      eligibleNote=met['eligible']), provisional=provisional)


def _limit(name, limit):
    title, unit = PARAMETERS.get(name, (name, ''))
    return title, number(limit, unit)


def _source(stage):
    names = '、'.join(str(k + 1) for k in stage['phone_observers'])
    if stage['share_from'] != 'phone':
        return f'觀測者 {names} 號：筆電備援（{stage["lost"]}）'
    x = stage['phone_vs_laptop']
    if x is None:
        return f'觀測者 {names} 號：{stage["device"] or "手機"}計算。筆電備援沒有算成，無法比對'
    count = f'（{x["other_count"]} 段的候選數不同，在容許範圍內）' if x['other_count'] else ''
    return (f'觀測者 {names} 號：{stage["device"] or "手機"}計算。和筆電備援比：{x["tracklets"]} 段短軌跡相同，觀測方向最多差 '
            f'{number(x["largest"].get("direction_arcsec", 0.0), "角秒")}；候選軌道都符合筆電的觀測{count}')


def _rehearsal(x):
    if x is None:
        return '沒有指定彩排結果，所以沒有比對'
    if 'error' in x:
        return f'彩排結果讀不到：{x["error"]}'
    same = x['only_here'] == x['only_there'] == 0
    groups = '分組全部相同' if same else f'這次有 {x["only_here"]} 組是彩排沒有的，彩排有 {x["only_there"]} 組是這次沒有的'
    return f'和彩排比（{x["folder"]}）：{groups}；分組相同且有兩段以上的軌道，位置最多差 {number(x["position_m"], "公尺")}'


def page_state(run):
    """What the page shows now. `result` is null until the scoring of this run has ended."""
    s = run.state()
    p, names = s['phone'], '、'.join(str(k + 1) for k in run.chosen)
    device = p['device'] or '手機'
    if s['lost']:
        phone = s['lost']
    elif p['status'] == 'returned':
        phone = f'{p["done"]} 段短軌跡已傳回，等待和筆電核對'
    elif p['status'] == 'done':
        phone = f'{p["done"]} 段短軌跡已算完並傳回'
    elif p['status'] == 'computing':
        phone = f'計算中：{p["done"]} / {p["total"]} 段短軌跡' if p['total'] is not None else '收到資料，開始計算'
    else:
        phone = '連線中'
    groups = sum(len(o['tracklets']) >= JOINED for o in _orbits(run)) if s['catalogue_ready'] else None
    needed, globe = _globe(run) if s['catalogue_ready'] else (None, None)
    out = dict(run_id=s['run_id'], percent=s['percent'], error=s['error'], backup=bool(s['lost']), catalogue_ready=s['catalogue_ready'], result=None,
               texts=dict(input=run.world.label, **run.world.notes, runId=f'執行 {s["run_id"]}', phoneTitle='筆電備援' if s['lost'] else device, phoneState=phone,
                          phoneShare=f'負責觀測者 {names} 號', laptopState=s['step'], percent=f'{s["percent"]}%',
                          trackletCount='計算中' if s['tracklets'] is None else str(s['tracklets']),
                          groupCount='計算中' if groups is None else str(groups), objectCount='計算中',
                          globeNote='目標的軌道還沒算出來' if globe is None else f'白點：目錄裡由 {needed} 次以上觀測算出的 {len(globe)} 條軌道'))
    if s['score_ready']:
        try:
            out['result'] = result(run.folder)
            out['texts'].update(out['result'].pop('texts'), objectCount=str(read(run.folder / 'result' / 'score.json')['found']))
        except (OSError, ValueError, KeyError, TypeError) as error:
            out.update(result=None, error=f'不能顯示成績：{error}')
    return out


def _orbits(run):
    return data.read_catalogue(run.folder / 'result' / 'catalogue.json')['orbits']


def _globe(run):
    """Least number of passes, and the bound orbits of the catalogue that have it."""
    needed, tracklets = read(run.config)['min_sightings'], data.read_tracks(run.folder / 'result' / 'tracks.bin')[0]
    return needed, [o for o in _orbits(run) if data.count_passes([tracklets[i] for i in o['tracklets']]) >= needed and o['state'] and not o['hyperbolic']]


def globe_orbits(run):
    """The orbits of _globe, propagated over the observed time (km, one list per orbit)."""
    if not run.state()['catalogue_ready']:
        return []
    x = np.array([o['state'] + [o['t_epoch_s']] for o in _globe(run)[1]]).reshape(-1, 7)
    times = run.world.globe_times()
    if not len(x):
        return []
    rows = [orbit.propagate(x[:, :3], x[:, 3:6], t - x[:, 6])[0] / 1000 for t in times]
    return np.round(np.stack(rows, 1)).astype(int).tolist()


def serve(run, view, port, streaks=None):
    """A server on 127.0.0.1 for one run (streaks: stage.streaks.load, or nothing to show); the caller runs serve_forever. OSError when the port is in use."""
    answers = {'/state': lambda: page_state(run), '/view': lambda: view, '/orbits': lambda: globe_orbits(run), '/streaks': lambda: streaks}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path, kind = self.path.split('?')[0], 'application/json'
            try:
                if path == '/':
                    kind, body = 'text/html', PAGE.read_bytes()
                elif path in answers:
                    body = json.dumps(answers[path](), ensure_ascii=False, allow_nan=False).encode()
                else:
                    self.send_error(404)
                    return
            except Exception as error:
                self.send_error(500, explain=repr(error))
                return
            self.send_response(200)
            self.send_header('Content-Type', f'{kind}; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    class Server(ThreadingHTTPServer):
        allow_reuse_address = os.name != 'nt'      # on Windows it would let two runs share a port, and the page show either
        daemon_threads = True

        def handle_error(self, *_):     # a browser that closes the connection early
            pass

    return Server(('127.0.0.1', port), Handler)
