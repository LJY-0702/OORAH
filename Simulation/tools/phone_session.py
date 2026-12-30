"""The whole phone test with one command (V2-07, #36): checks the phone, runs every item, asks for the cable only at the end.

    python -B Simulation/tools/phone_session.py --prepare       # without the phone, once, about 4 minutes: small world and images
    python -B Simulation/tools/phone_session.py                 # with the phone, about 14 minutes; again: only what has not passed yet
        [--only same junk long cable] [--minutes 10] [--adb <adb.exe>] [--output <folder>]

Every item is one call of run_phone_test.py, with the images (1280 x 960) of the busiest camera of the world of run_small_chain.py:
  same, junk, long    without you; the phone must stay on the cable with the app on the screen
  cable               waits for Enter, then you pull the cable and plug it in again
The times of M1 and of the events are what the app writes on its own screen, read with `uiautomator dump`. They are recorded, not judged:
no document has a limit for them.

This program starts the app when it is not on the screen. It installs and uninstalls nothing: it shows the commands and waits.
Only a Galaxy S24+ (SM-S926...) counts for #36; the report calls every other phone practice.

Output, one folder for a phone and its app version: summary.md (the table), session.json (bastion.phone-session/1), <item>-<n>/ (run_phone_test.py).
Every attempt at an item stays in both files, also one that was stopped. Exit code 0: nothing is left of #36, see gaps(): every item has passed, and
the temperature and the times of the events are there.
"""
import argparse
import csv
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import time
import xml.etree.ElementTree as ElementTree
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder

import numpy as np

from adapter.provenance import git_state
from stage import phone
from stage.compare import LABELS, load_tolerance
from stage.control import PHONE_CONFIG
from stage.world import ImageWorld
from tools import run_phone_test, run_small_chain

SCHEMA = 'bastion.phone-session/1'
APP, MODEL = 'org.bastion.phone', 'SM-S926'     # the app; the phone of 07, every region of it
ITEMS = dict(same='手機和筆電找到相同物體（一台相機的短軌跡與候選軌道）', junk='壞掉的資料不會讓程式關閉', long='連續執行不中斷', cable='拔線會被發現，插回去可以再用')
LONG_MINUTES = 10       # 08 section 3, V2-07
LOW_BATTERY = 20        # percent; only so that the phone does not switch off or save power during the test
PLATFORM_TOOLS = Path('C:/platform-tools/adb.exe')      # where 03 puts it
POLL_S = 3.0


def say(text=''):
    print(text, flush=True)


class Adb:
    def __init__(self, program):
        self.program = program

    def __call__(self, *args):
        """What the command printed; '' when it failed."""
        try:
            return subprocess.run([self.program, *args], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30).stdout
        except subprocess.TimeoutExpired:
            return ''
        except OSError as error:
            raise RuntimeError(f'不能執行 adb（{error}）。用 --adb 寫出 adb.exe 的位置') from None


def on_screen(adb):
    return any(f' {APP}/' in line for line in adb('shell', 'dumpsys', 'window').splitlines() if 'mCurrentFocus' in line)


def look_at(adb, commit_changed):
    """(what is known about the phone, what the user must do first or None)"""
    if why := run_phone_test.not_connected(adb('devices')):
        return {}, why
    about = dict(model=adb('shell', 'getprop', 'ro.product.model').strip(), maker=adb('shell', 'getprop', 'ro.product.manufacturer').strip(),
                 android=adb('shell', 'getprop', 'ro.build.version.release').strip())
    apk = Path(adb.program).with_name(f'bastion-phone-protocol-{phone.PROTOCOL[-1]}.apk')
    install, uninstall = f'& "{adb.program}" install "{apk}"', f'& "{adb.program}" uninstall {APP}'
    version = re.search(r'versionName=(.*)', adb('shell', 'dumpsys', 'package', APP))
    if not version:
        return about, f'手機上沒有 BASTION。在另一個 PowerShell 視窗執行（檔案怎麼下載見 03 的「接上手機」）：\n  {install}'
    about['app'] = version[1].strip()
    if not re.match(rf'協定 {phone.PROTOCOL[-1]}\b', about['app']):
        return about, f'手機上的 BASTION 是「{about["app"]}」，筆電要協定 {phone.PROTOCOL[-1]}。在另一個 PowerShell 視窗執行這兩行：\n  {uninstall}\n  {install}'
    about['app_behind'] = commit_changed(about['app'].split('，')[-1])
    about['update'] = [uninstall, install]
    level = re.search(r'^\s*level: (\d+)', adb('shell', 'dumpsys', 'battery'), re.M)
    about['battery_percent'] = int(level[1]) if level else None
    if level and int(level[1]) < LOW_BATTERY:
        return about, f'手機電量只有 {level[1]}%，先充到 {LOW_BATTERY}% 以上'
    if 'mWakefulness=Awake' not in adb('shell', 'dumpsys', 'power'):
        return about, '手機螢幕關著：打開螢幕並解鎖'
    if not on_screen(adb):
        adb('shell', 'am', 'start', '-W', '-n', f'{APP}/.MainActivity')
        if not on_screen(adb):
            return about, '手機畫面上不是 BASTION：解鎖手機，打開 BASTION，讓它留在畫面上'
    return about, None


def app_behind(commit):
    """Whether the program of the phone has changed in this repository since the app was built; None: unknown."""
    code = subprocess.run(['git', '-C', str(ROOT.parent), 'diff', '--quiet', commit, 'HEAD', '--', 'Simulation/phone', 'Simulation/od/cpp'], capture_output=True).returncode
    return {0: False, 1: True}.get(code)


def wait_for_phone(adb, limit_s):
    """Tells the user what to do until the phone is ready."""
    told, end = None, time.monotonic() + limit_s
    while True:
        about, todo = look_at(adb, app_behind)
        if not todo:
            return about
        if todo != told:
            say(f'\a>>> {todo}\n    做好之後這裡會自己繼續。')
            told = todo
        if time.monotonic() > end:
            raise RuntimeError(f'等了 {limit_s / 60:.0f} 分鐘，手機還沒準備好：{todo}')
        time.sleep(POLL_S)


def screen_text(adb):
    """The text of our app, and of nothing else, as the screen shows it; '' when it cannot be read."""
    for _ in range(3):      # it needs a quiet moment of the screen
        if not on_screen(adb):
            return ''
        page = re.search(r'<\?xml.*</hierarchy>', adb('exec-out', 'uiautomator', 'dump', '/dev/tty'), re.S)
        if page:
            texts = [x.get('text', '') for x in ElementTree.fromstring(page[0].split('?>', 1)[1]).iter('node') if x.get('package') == APP]
            return next((x for x in texts if x.startswith('版本：')), '')
    return ''


def speed(text, images, searched, most):
    """The app's own times (Server.java) over the newest jobs with so many images, at most `most` of them; None when there are none."""
    jobs, open_job = [], False
    for line in text.splitlines():      # newest first: a job, then its events from the last to the first
        if job := re.match(r'\S+：\d+ 個光點，(\d+) 個事件；M2 ([\d.]+) 秒，M3 ([\d.]+) 秒', line):
            jobs.append(dict(tracks_s=float(job[2]) + float(job[3]), events=[]))
            open_job = True
        elif (event := re.match(r'事件 (\d+)：(\d+) 張影像，M1 ([\d.]+) 秒', line)) and open_job:
            jobs[-1]['events'].append((int(event[2]), float(event[3])))
            open_job = event[1] != '1'
    jobs = [x for x in jobs if images and sum(n for n, _ in x['events']) == images][:most]
    if not jobs:
        return None
    m1 = [sum(s for _, s in x['events']) for x in jobs]
    events = [s + x['tracks_s'] / len(x['events']) for x in jobs for _, s in x['events']]
    return dict(jobs=len(jobs), images=images, searched=searched, m1_ms_per_image=round(1000 * statistics.median(m1) / images, 1), m1_ms_per_image_slowest_job=round(1000 * max(m1) / images, 1),
                m1_ms_per_searched_image=round(1000 * statistics.median(m1) / searched, 1), events=len(jobs[0]['events']), event_s=round(statistics.median(events), 2), event_s_slowest=round(max(events), 2),
                m2_m3_s_per_job=round(statistics.median(x['tracks_s'] for x in jobs), 3))


def count_images(file):
    """(all, those M1 searches for targets) of a file of image messages; the others only teach it the sky."""
    everything = searched = 0
    with open(file, 'rb') as f:
        while line := f.readline():
            head = zlib.decompressobj().decompress(f.read(json.loads(line)['bytes']), 32)      # stage/phone_data.py: number 3 is `search`
            everything, searched = everything + 1, searched + int(np.frombuffer(head, '<f8')[3])
    return everything, searched


def prepare(a, commit):
    """The world, its images and what the phone gets, made once for a version of the program. Returns the input of the tests."""
    folder = a.images or ROOT / 'outputs' / 'phone-session' / f'images-{commit[:7]}'
    spots = folder / 'noisy' / 'detections.npz'
    if not spots.is_file():
        say('準備小世界與影像（第一次約 4 分鐘，之後不用；這段時間不需要你）')
        run_small_chain.world_folder(a.world, a.setup_cache)
        run_small_chain.images(a.world, folder, a.stars, a.setup_cache)
    world = ImageWorld(a.world, spots)
    observer = world.busiest()
    if not world.phone_images([observer]):
        run_small_chain.tool('make_phone_images.py', '--chain', folder, '--noise', 'noisy', '--world', a.world, '--stars', a.stars, '--observers', observer)
    everything, searched = count_images(world.phone_images([observer]))
    fps = json.loads((folder / 'chain.json').read_text(encoding='utf-8'))['settings']['fps']
    return dict(spots=spots, observer=observer, images=everything, searched=searched, camera_hz=fps)


def run_item(name, a, place, given, adb):
    """One call of run_phone_test.py, into the new folder `place`, and what is kept of it."""
    run_phone_test.main([str(x) for x in ('--world', a.world, '--detections', given['spots'], '--observers', given['observer'], '--tests', name, '--minutes', a.minutes, '--adb', adb.program, '--output', place)])
    record = json.loads((place / 'result.json').read_text(encoding='utf-8'))
    x = dict(dict(ok=False, problem=record['error'] or '沒有結果'), **record['tests'].get(name, {}), folder=place.name, finished=time.strftime('%Y-%m-%dT%H:%M:%S%z'), program=git_state(ROOT.parent))
    if name == 'long':
        with (place / 'temperature.csv').open(encoding='utf-8') as f:
            x['thermal_status_max'] = max((int(row['thermal_status']) for row in csv.DictReader(f) if row['thermal_status']), default=None)
        if x['ok'] and a.minutes < LONG_MINUTES:
            x.update(ok=False, problem=f'只跑了 {a.minutes:g} 分鐘，驗收要 {LONG_MINUTES} 分鐘')
    if name == 'same':
        x['limits'] = load_tolerance(PHONE_CONFIG)
    if name in ('same', 'long'):
        x['speed'] = speed(screen_text(adb), given['images'], given['searched'], x.get('runs') or 1)
    return x


def numbers(name, x):
    """The number of an item for the table."""
    if name == 'same' and 'judged' in x:
        off = x['largest'].get('direction_arcsec', 0)
        return f'{x["tracklets"]} 段短軌跡、{x["judged"]} 段比過候選軌道；方向最多差{"不到 0.001" if off < 0.001 else f" {off:.3f}"} 角秒，照暫定的容許值判斷'
    if name == 'junk' and 'lines' in x:
        return f'{len(x["lines"])} 種都被拒絕，下一個工作照常完成'
    if name == 'long' and 'minutes' in x:
        level = '沒有記錄' if x['thermal_status_max'] is None else f'最高 {x["thermal_status_max"]}（0＝沒有降速）'
        return f'{x["minutes"]:.1f} 分鐘、{x["runs"]} 次結果相同；' + ('**溫度沒有記錄**' if x['temperature_max'] is None else f'電池最高 {x["temperature_max"]} °C') + f'，降速等級{level}'
    if name == 'cable' and 'noticed_s' in x:
        return f'{x["noticed_s"]} 秒發現（上限 {run_phone_test.NOTICE_S:g} 秒）' + ('，插回後可用' if x['works_again'] else '')
    return ''


def result(x):
    """The latest attempt, and what became of the earlier ones."""
    if not x:
        return '還沒測'
    old = [f'第 {k} 次' + ('通過' if y['ok'] else f'沒通過：{y.get("problem")}') for k, y in enumerate(x.get('earlier', []), 1)]
    return ('通過' if x['ok'] else '**沒通過**') + (f'（第 {len(old) + 1} 次；{"；".join(old)}）' if old else '')


def times(items):
    """The times to show: those of the long run, else of the short one."""
    return next((items[name]['speed'] for name in ('long', 'same') if items.get(name, {}).get('speed')), None)


def gaps(session):
    """What is missing for #36: [(item that would mend it or None, text)]. It asks for the temperature and the times too, not only for four passes."""
    items, about = session['items'], session['phone']
    out = [(name, f'{title}：{"沒通過" if name in items else "還沒測"}') for name, title in ITEMS.items() if not items.get(name, {}).get('ok')]
    if items.get('long', {}).get('ok') and items['long']['temperature_max'] is None:
        out.append(('long', '溫度沒有記錄'))
    if items.get('same', {}).get('ok') and not times(items):
        out.append(('same', '每個事件的用時沒有讀到'))
    done = [x['program'] for x in items.values()]
    if len({x['commit'] for x in done}) > 1 or any(x['dirty'] for x in done):
        out.append((None, '各項不是用同一版、已提交的筆電程式測的：加 `--output <新資料夾>` 全部重跑'))
    if about.get('app_behind') is not False:
        out.append((None, ('手機程式比筆電這一版舊' if about.get('app_behind') else '查不出手機程式是不是最新的') + '，換新版後全部重跑：' + '、'.join(f'`{x}`' for x in about['update'])))
    return out


def summary(session):
    """The table in Chinese."""
    about, items = session['phone'], session['items']
    counts = about['model'].startswith(MODEL)
    out = [f'# 手機測試：{about["maker"]} {about["model"]}（Android {about["android"]}，BASTION {about["app"]}）', '',
           '**這是 S24+，算 #36 的驗收。**' if counts else '**這不是 S24+，只算練習，不能當 #36 的驗收。**', '', '| 項目 | 結果 | 數字 |', '|---|---|---|']
    for name, title in ITEMS.items():
        x = items.get(name)
        text = '' if not x else numbers(name, x) if x['ok'] else '；'.join(t for t in (x.get('problem'), numbers(name, x)) if t)
        out.append(f'| {title} | {result(x)} | {text} |')
    s, hz = times(items), session['input']['camera_hz']
    if s:
        keeps = '跟得上' if s['m1_ms_per_searched_image'] < 1000 / hz else '跟不上'
        out += [f'| 每個事件用時（一段影像，M1 到 M3） | 只記錄 | 中位數 {s["event_s"]} 秒，最慢 {s["event_s_slowest"]} 秒（{s["images"]} 張分成 {s["events"]} 段；其中 M2、M3 共 {s["m2_m3_s_per_job"]} 秒）；手機畫面上最近 {s["jobs"]} 次 |',
                f'| M1 每張影像用時（#69） | 只記錄 | {s["m1_ms_per_image"]} 毫秒，最慢的一次平均 {s["m1_ms_per_image_slowest_job"]} 毫秒；只算要找目標的影像是 {s["m1_ms_per_searched_image"]} 毫秒 |', '',
                f'M1 用時沒有訂過門檻，所以只記錄。對照：相機每秒 {hz:g} 張（07 第 3 節，Stargaze 2.1.1 節），也就是每 {1000 / hz:.0f} 毫秒一張；這支手機平均{keeps}一台相機（推論：每張用時和 1 Hz 送影像時相同）。']
    elif items:
        out += ['| 每個事件、M1 每張影像用時 | 沒有讀到 | 重跑 `--only same` 再讀一次，或把手機畫面拍下來 |']
    if (x := items.get('same')) and x.get('limits') and x.get('largest'):
        out += ['', '手機和筆電最多差多少（容許值是**暫定**的，使用者看過 S24+ 的數字後才定案）：', '', '| 欄位 | 最多差 | 暫定容許值 |', '|---|---|---|',
                *(f'| {LABELS[k]}（`{k}`） | {v:.2g} | {x["limits"][k]:g} |' for k, v in x['largest'].items())]
    left = gaps(session)
    out += ['', ('全部通過。' if counts else '練習全部通過。') if not left else '**還沒完成**，還差：']
    out += [f'- {text}' for _, text in left]
    if again := [name for name, _ in left if name]:
        out += ['', f'再執行一次同一個指令，只會做還差的。只做一項：`--only {again[0]}`']
    return '\n'.join(out) + '\n'


def ask_for_enter():
    """False when nobody is there."""
    if os.name == 'nt' and sys.stdin and sys.stdin.isatty():
        import msvcrt
        while msvcrt.kbhit():       # keys pressed during the ten minutes
            msvcrt.getwch()
    try:
        input('\a>>> 剩下拔線測試，約 1 分鐘。回到手機旁，準備好了按 Enter ')
        return True
    except EOFError:
        say('\n沒有人按 Enter，拔線測試留到下次。')
        return False


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')
    out = ROOT / 'outputs'
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--prepare', action='store_true', help='only make the world and the images; no phone needed')
    ap.add_argument('--only', choices=ITEMS, nargs='+', help='these items, also when they have passed before')
    ap.add_argument('--minutes', type=float, default=LONG_MINUTES, help=f'of `long`; less than {LONG_MINUTES} does not pass')
    ap.add_argument('--adb', default=str(PLATFORM_TOOLS) if PLATFORM_TOOLS.is_file() else shutil.which('adb') or 'adb')
    ap.add_argument('--wait', type=float, default=15, help='minutes to wait for the phone to be ready')
    ap.add_argument('--output', type=Path, help='default: outputs/phone-session/<model>-<app version>')
    ap.add_argument('--world', type=Path, default=out / 'small-world-1', help='built when absent')
    ap.add_argument('--images', type=Path, help='default: outputs/phone-session/images-<version of this program>')
    ap.add_argument('--stars', type=Path, default=out / 'stars-v12.npz')
    ap.add_argument('--setup-cache', type=Path, default=ROOT / '.setup-cache', help='a git worktree has none: give that of the main folder')
    a = ap.parse_args(argv)
    adb = Adb(a.adb)
    try:
        commit = git_state(ROOT.parent)['commit']
        if a.prepare:
            prepare(a, commit)
            say('準備好了。接上手機後執行同一個指令，不加 --prepare。')
            return 0
        about = wait_for_phone(adb, 60 * a.wait)        # first: the user is here now
        say(f'手機：{about["maker"]} {about["model"]}，BASTION {about["app"]}，電量 {about["battery_percent"]}%')
        folder = a.output or out / 'phone-session' / re.sub(r'[^\w-]+', '-', f'{about["model"]}-{about["app"].split("，")[-1]}')
        file = folder / 'session.json'
        old = json.loads(file.read_text(encoding='utf-8')) if file.is_file() else None
        if old and (old['phone']['model'], old['phone']['app']) != (about['model'], about['app']):
            raise ValueError(f'{folder} 是另一支手機或另一版手機程式的結果，用 --output 換一個資料夾')
        given = prepare(a, commit)
        session = dict(schema=SCHEMA, phone=about, counts_for_acceptance=about['model'].startswith(MODEL), input={k: v for k, v in given.items() if k != 'spots'}, items=old['items'] if old else {})
        folder.mkdir(parents=True, exist_ok=True)

        def keep():
            for path, text in ((file, json.dumps(session, ensure_ascii=False, indent=1)), (folder / 'summary.md', summary(session))):
                path.with_suffix('.tmp').write_text(text, encoding='utf-8')
                os.replace(path.with_suffix('.tmp'), path)
        todo = [name for name in ITEMS if (name in a.only if a.only else name in {x for x, _ in gaps(session)})]
        for name in todo:
            say(f'\n== {ITEMS[name]}（第 {todo.index(name) + 1} / {len(todo)} 項）')
            if name == 'cable' and not ask_for_enter():
                break
            wait_for_phone(adb, 60 * a.wait)
            place = next(p for k in range(1, 1000) if not (p := folder / f'{name}-{k}').exists())
            old = session['items'].get(name)
            earlier = [*old.get('earlier', []), {k: v for k, v in old.items() if k != 'earlier'}] if old else []
            # on the disk before it starts, so that a stopped attempt is seen too
            session['items'][name] = dict(ok=False, problem='中斷，沒有做完', folder=place.name, started=time.strftime('%Y-%m-%dT%H:%M:%S%z'), program=git_state(ROOT.parent), earlier=earlier)
            keep()
            session['items'][name] = dict(run_item(name, a, place, given, adb), earlier=earlier)
            keep()
        keep()
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        say(f'錯誤：{error}\n再執行一次同一個指令就會從沒做完的地方繼續。')
        return 1
    except KeyboardInterrupt:
        say('\n停止了。再執行一次同一個指令就會從沒做完的地方繼續。')
        return 1
    say('\n' + summary(session) + f'\n結果資料夾：{folder}')
    return 1 if gaps(session) else 0


if __name__ == '__main__':
    raise SystemExit(main())
