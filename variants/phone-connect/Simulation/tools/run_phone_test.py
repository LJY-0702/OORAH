"""Tests the phone on the cable (V2-07): same result as the laptop, minutes without a break, a pulled cable is noticed.

    python -B Simulation/tools/run_phone_test.py                      # small made-up world, made in about half a minute
    python -B Simulation/tools/run_phone_test.py --world <folder> [--detections <detections.npz>] --observers 7
        [--tests same junk long cable] [--minutes 10] [--deadline 300] [--adb <adb.exe>] [--output <new folder>]

The app must be open on the phone. The script runs `adb forward` itself. With --detections the phone gets the images
that make_phone_images.py has stored for these observers and runs M1 to M3; without such images the spots M1 found on the laptop; without
--detections ideal directions with 10 arcsec noise. The made-up world has images; --spots sends its spots instead.
  same    one job; the phone's file against our own copy, with the limits of contracts/stage-default.json
  junk    lines no laptop sends (deeply nested, no JSON, impossible sizes) and, when it gets images, damaged ones: the app must
          refuse them, stay and do the next job
  long    the same job again and again for --minutes; every answer must equal the first; temperature.csv has the temperature
  cable   jobs until you pull the cable: it must be noticed within 10 s of the phone's last sign of life; then you plug it in again

Output: result.json, temperature.csv, the phone's files. Exit code 0: every chosen test passed. For trying the script without a
phone: --address HOST:PORT (no adb), and --unplug COMMAND, which is run instead of asking you to pull the cable.
"""
import argparse
import csv
import json
import math
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder

import numpy as np

from od import data
from stage import phone
from stage.compare import compare_tracks, load_tolerance
from stage.control import PHONE_CONFIG
from stage.world import IdealWorld, ImageWorld
from tools import run_od

PORT = 8800                 # of the app: phone/java/org/bastion/phone/Server.java
NOTICE_S = 10.0             # a pulled cable
UNPLUG_WAIT_S, PLUG_WAIT_S = 120.0, 180.0
JUNK_S = 20.0
SILENT_S = 10.0             # a phone that says nothing for so long has not ended a junk line
MEASURE_S = 10.0            # between two temperatures


def not_connected(devices):
    """What `adb devices` printed -> why there is no phone to talk to, or None."""
    found = [line.split('\t') for line in devices.splitlines() if '\t' in line]
    if not found:
        return '找不到手機：檢查傳輸線，並打開 USB 偵錯'
    if len(found) > 1:
        return '接了不只一支手機，請只留一支'
    if found[0][1] != 'device':
        return '手機還沒有允許這台電腦：看手機畫面，按「允許」'
    return None


class Phone:
    """Sends jobs and keeps what the phone says about itself."""

    def __init__(self, a, world, log):
        self.a, self.world, self.log = a, world, log
        self.job, self.payload, self.states = world.phone_input(a.observers)
        self.job['run_id'] = 'phone-test'
        self.images = self.job['images'] and world.phone_images(a.observers)
        self.device, self.heard, self.runs, self.temperatures = None, time.monotonic(), 0, []
        self.start = time.monotonic()

    def adb(self, *args):
        try:
            return subprocess.run([self.a.adb, *map(str, args)], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RuntimeError(f'不能執行 adb（{error}）。用 --adb 寫出 adb.exe 的位置') from None

    def connect(self):
        """Makes the phone reachable at self.address. Returns the reason when it is not, else None."""
        if self.a.address:
            host, _, port = self.a.address.rpartition(':')
            self.address = host, int(port)
            return None
        self.address = '127.0.0.1', PORT
        if why := not_connected(self.adb('devices').stdout):
            return why
        done = self.adb('forward', f'tcp:{PORT}', f'tcp:{PORT}')
        return done.stderr.strip() if done.returncode else None

    def _news(self, **news):
        self.heard = time.monotonic()
        self.device = news.get('device') or self.device

    def measure(self):
        """Battery temperature and Android's thermal status (0: not throttled), from adb; nothing without adb."""
        if self.a.address:
            return
        battery = re.search(r'^\s*temperature: (-?\d+)', self.adb('shell', 'dumpsys', 'battery').stdout, re.M)
        thermal = re.search(r'Thermal Status: (\d+)', self.adb('shell', 'dumpsys', 'thermalservice').stdout)
        if battery:
            self.temperatures.append(int(battery[1]) / 10)
            self.log.writerow([round(time.monotonic() - self.start, 1), self.runs, self.temperatures[-1], thermal[1] if thermal else ''])

    def ask(self, path):
        """One job; writes the phone's file and returns the seconds it took. Raises PhoneLost."""
        self.runs += 1
        begin = self.heard = time.monotonic()
        link = phone.SocketLink(*self.address)
        try:
            content = phone.fetch(link, self.job, self.payload, self.a.deadline, self._news, self.images)
        finally:
            link.close()
        path.write_bytes(content)
        phone.check_tracks(path, self.job, self.payload, self.states, load_tolerance(PHONE_CONFIG)['observer_position_m'])
        return time.monotonic() - begin


def say(text):
    print(text, flush=True)


def same_objects(result):
    """The verdict on what compare_tracks found. The same needs at least one tracklet whose orbits could be judged."""
    nothing = None if result['judged'] else '沒有一段短軌跡有符合觀測的軌道，無法判斷是否相同'
    problem = result['problem'] or nothing
    return dict(result, ok=problem is None, problem=problem)


def test_same(p, folder):
    path, own = folder / 'phone.bin', folder / 'laptop'
    code = run_od.main([str(x) for x in (*p.world.od_arguments(), '--observers', *p.a.observers, '--tracks-only', '--workers', 2, '--output', own)])
    if code:
        raise RuntimeError('筆電自己的那一份沒有算成')
    seconds = p.ask(path)
    result = compare_tracks(path, own / 'tracks.bin', load_tolerance(PHONE_CONFIG))
    count = len(data.read_tracks(own / 'tracks.bin')[0])
    out = dict(same_objects(result), seconds=round(seconds, 2), laptop_tracklets=count)
    say(f'  筆電找到 {count} 段短軌跡，{out["judged"]} 段的候選軌道可以判斷，{out["unfit"]["tracklets"]} 段沒有軌道符合觀測，只記錄')
    return out


def damaged_images(file):
    """The first image of the job, spoiled in several ways: name -> bytes to send."""
    with open(file, 'rb') as f:
        line = json.loads(f.readline())
        payload = f.read(line['bytes'])

    def message(content, raw):
        return json.dumps(dict(line, raw=raw, bytes=len(content))).encode() + b'\n' + content
    raw = zlib.decompress(payload)
    head = np.frombuffer(raw, '<f8', 8).copy()      # phone_data.py: number 6 is the width, 7 the height
    head[7] -= 1                                    # one row less: right in itself, but no camera of this job
    smaller = head.astype('<f8').tobytes() + raw[64:len(raw) - 2 * int(head[6])]
    middle = len(payload) // 2
    return {'image: damaged': message(payload[:middle] + bytes([payload[middle] ^ 255]) + payload[middle + 1:], line['raw']),
            'image: longer than it says': message(payload, line['raw'] - 8), 'image: shorter than it says': message(payload, line['raw'] + 8),
            'image: of another camera': message(zlib.compress(smaller, 1), len(smaller)), 'image: cut': message(payload, line['raw'])[:-middle]}


def ends(p, line):
    """Sends a line; the phone's answer does not matter, but it must end the connection."""
    link = phone.SocketLink(*p.address)
    try:
        link.open(time.monotonic() + JUNK_S)    # as for a job: a connect that hangs is tried again
        s = link.socket
        s.settimeout(SILENT_S)
        s.sendall(line)
        s.shutdown(socket.SHUT_WR)
        end = time.monotonic() + JUNK_S
        try:
            while s.recv(1 << 16):
                if time.monotonic() > end:
                    return False
        except TimeoutError:
            return False
        except OSError:
            pass                    # reset by the phone: ended too
        return True
    finally:
        link.close()


def refuses(p, name, stream, folder):
    """Sends the job with these bytes instead of its images. Returns what is wrong with the phone's answer, or None."""
    file = folder / 'damaged.bin'
    file.write_bytes(stream)
    link = phone.SocketLink(*p.address)
    if name.endswith('cut'):            # the laptop goes away in the middle of an image
        whole = link.stream
        link.stream = lambda file, end: (whole(file, end), link.socket.shutdown(socket.SHUT_WR))
    try:
        phone.fetch(link, p.job, p.payload, JUNK_S, lambda **_: None, file)
        return '傳回了結果'
    except phone.PhoneLost as error:
        return None if '錯誤' in str(error) or name.endswith('cut') and '中斷' in str(error) else str(error)
    finally:
        link.close()


def test_junk(p, folder):
    junk = {'nested': b'{"a":' + b'[' * 500_000 + b'\n', 'text': b'\xff\x00hello\n', 'size': json.dumps(dict(type='job', protocol=phone.PROTOCOL, bytes=-1)).encode() + b'\n',
            'npz': json.dumps(dict(type='job', protocol=phone.PROTOCOL, bytes=4)).encode() + b'\nnone', 'cut': b'{"type"'}
    spoiled = damaged_images(p.images) if p.images else {}
    for name, line in (junk | spoiled).items():
        if name in spoiled:
            if problem := refuses(p, name, line, folder):
                return dict(ok=False, problem=f'傳了 {name}，手機沒有拒絕：{problem}')
        else:
            try:
                ended = ends(p, line)
            except (phone.PhoneLost, OSError) as error:
                return dict(ok=False, problem=f'傳 {name} 時連線失敗：{error}')
            if not ended:
                return dict(ok=False, problem=f'傳了 {name} 之後，手機沒有結束連線')
        try:
            p.ask(folder / 'junk.bin')
        except phone.PhoneLost as error:
            return dict(ok=False, problem=f'傳了 {name} 之後，下一個工作失敗：{error}')
    return dict(ok=True, lines=[*junk, *spoiled])


def test_long(p, folder):
    first, seconds, begin, end = None, [], time.monotonic(), time.monotonic() + 60 * p.a.minutes
    old, measured = len(p.temperatures), -math.inf
    while time.monotonic() < end or not seconds:
        path = folder / 'long.bin'
        seconds.append(p.ask(path))
        content = path.read_bytes()
        if time.monotonic() - measured > MEASURE_S:
            p.measure()
            measured = time.monotonic()
            say(f'  第 {len(seconds)} 次，{seconds[-1]:.2f} 秒，{(time.monotonic() - begin) / 60:.1f} / {p.a.minutes:g} 分鐘' + (f'，{p.temperatures[-1]} °C' if p.temperatures else ''))
        if first is None:
            first = content
        if content != first:
            return dict(ok=False, problem=f'第 {len(seconds)} 次的結果和第 1 次不同', runs=len(seconds))
    p.measure()
    seen = p.temperatures[old:]
    return dict(ok=True, runs=len(seconds), minutes=round((time.monotonic() - begin) / 60, 2), first_s=round(seconds[0], 2), last_s=round(seconds[-1], 2), slowest_s=round(max(seconds), 2),
                temperature_first=seen[0] if seen else None, temperature_last=seen[-1] if seen else None, temperature_max=max(seen, default=None))


def test_cable(p, folder):
    path, end, asked = folder / 'cable.bin', time.monotonic() + UNPLUG_WAIT_S, False
    try:
        while time.monotonic() < end:
            p.ask(path)
            if not asked:       # the first job shows that the line is good
                asked = True
                if p.a.unplug:
                    subprocess.Popen(p.a.unplug, shell=True)
                else:
                    say('>>> 現在把傳輸線拔掉 <<<')
        return dict(ok=False, problem=f'{UNPLUG_WAIT_S:g} 秒內沒有斷線')
    except phone.PhoneLost as error:
        reason, noticed = str(error), time.monotonic() - p.heard
    if not asked:
        return dict(ok=False, problem=f'拔線之前就斷了：{reason}')
    say(f'  發現斷線（{reason}），離手機最後一次回報 {noticed:.1f} 秒')
    if not p.a.unplug:
        say('>>> 請把傳輸線插回去，手機上的 BASTION 要開著；手機又問「允許 USB 偵錯？」就按「允許」 <<<')
    end, why = time.monotonic() + PLUG_WAIT_S, ''
    while time.monotonic() < end:
        why = p.connect()
        if not why:
            try:
                p.ask(path)
                return dict(ok=noticed <= NOTICE_S, reason=reason, noticed_s=round(noticed, 1), works_again=True)
            except phone.PhoneLost as error:
                why = str(error)
        time.sleep(1)
    return dict(ok=False, reason=reason, noticed_s=round(noticed, 1), works_again=False, problem=f'插回去之後連不上：{why}')


TESTS = dict(same=(test_same, '手機和筆電找到相同物體'), junk=(test_junk, '看不懂的內容不會讓程式關閉'), long=(test_long, '連續執行不中斷'), cable=(test_cable, '拔線會被發現，插回去可以再用'))


def small_world(folder, spots):
    """The made-up world of verify_image_chain.py and what M1 finds in cameras 0 and 1: (world, detections, observers)."""
    from tools import make_phone_images, run_image_chain, verify_image_chain as small
    world, chain = folder / 'world', folder / 'chain'
    small.make_world(world)
    stars = world / 'stars.npz'
    args = ('--world', world, '--stars', stars, '--output', chain, '--every', small.EVERY, '--to-hour', small.SECONDS / 3600, '--noise', 'clean', '--target-free', 0, 0,
            '--workers', 2, '--images-only')
    if run_image_chain.main([str(x) for x in args]):
        raise RuntimeError('不能產生小世界')
    if not spots and make_phone_images.main([str(x) for x in ('--chain', chain, '--world', world, '--stars', stars, '--observers', 0, 1)]):
        raise RuntimeError('不能產生手機影像')
    return world, chain / 'clean' / 'detections.npz', [0, 1]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--world', type=Path, help='default: a small made-up one')
    ap.add_argument('--detections', type=Path)
    ap.add_argument('--observers', type=int, nargs='+')
    ap.add_argument('--to-hour', type=float, default=2.0, help='without --detections: end of the time window')
    ap.add_argument('--tests', choices=TESTS, nargs='+', default=list(TESTS))
    ap.add_argument('--minutes', type=float, default=10.0)
    ap.add_argument('--deadline', type=float, default=300.0, help='seconds for one job')
    ap.add_argument('--adb', default=shutil.which('adb') or 'adb')
    ap.add_argument('--address')
    ap.add_argument('--spots', action='store_true')
    ap.add_argument('--unplug')
    ap.add_argument('--output', type=Path, default=ROOT / 'outputs' / 'phone-test' / time.strftime('%Y%m%d-%H%M%S'))
    a = ap.parse_args(argv)
    if bool(a.world) != bool(a.observers) or a.detections and not a.world:
        ap.error('--world 要和 --observers 一起用；--detections 要有 --world')
    if a.output.exists():
        ap.error(f'{a.output} 已經存在，換一個新的資料夾')
    a.output.mkdir(parents=True)
    results, error = {}, None
    with (a.output / 'temperature.csv').open('w', newline='', encoding='utf-8') as f:
        log = csv.writer(f)
        log.writerow(['seconds', 'job', 'battery_c', 'thermal_status'])
        p = None
        try:
            if not a.world:
                say('產生小世界（約半分鐘）')
                a.world, a.detections, a.observers = small_world(a.output, a.spots)
            a.observers = sorted(set(a.observers))
            p = Phone(a, ImageWorld(a.world, a.detections) if a.detections else IdealWorld(a.world, 10.0, 42, 0.0, a.to_hour), log)
            say(f'手機收到{"影像，跑 M1 到 M3" if p.images else "光點，跑 M2、M3"}')
            if why := p.connect():
                raise RuntimeError(why)
            for name in a.tests:
                say(f'── {TESTS[name][1]}')
                try:
                    results[name] = TESTS[name][0](p, a.output)
                except phone.PhoneLost as lost:
                    results[name] = dict(ok=False, problem=str(lost))
                f.flush()
                r = results[name]
                say(f'{"通過" if r["ok"] else "沒通過"}：{TESTS[name][1]} {r.get("problem") or ""}')
        except (RuntimeError, OSError, ValueError, KeyError) as problem:
            error = str(problem)
            say(f'錯誤：{error}')
    good = not error and all(r['ok'] for r in results.values())
    record = dict(schema='bastion.phone-test/1', device=p and p.device, images=bool(p and p.images), tests=results, error=error)
    (a.output / 'result.json').write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding='utf-8')
    say(f'結果在 {a.output}')
    return 0 if good else 1


if __name__ == '__main__':
    raise SystemExit(main())
