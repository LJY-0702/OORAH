"""The first S24+ test, led step by step. The user plugs, unplugs and presses Enter; everything else happens here.

    python -B s24_test.py --data <folder with pictures/ and prepared.pkl> [--rehearse] [--only check,live]
--rehearse: no phone and no adb. A simulated phone, a pretend adb (no cable, not yet authorised, old app) and a relay that "unplugs".
Everything goes into <data>/../results/<time>/. Nothing is built; the app is installed from C:/platform-tools if missing or old.
Every ending (done, error, Ctrl+C) says how to restore the phone, stops the adb server if this program started it, and releases the laptop lock.
A closed window cannot say anything: so the reminder is also given at the start and where a setting is asked for, and again at the next start.
"""
import argparse
import functools
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import webbrowser

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
HERE = Path(__file__).resolve().parent
SIM = HERE.parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent/'live-two-satellites'), str(SIM)]
import check  # noqa: E402
import engine  # noqa: E402
import live_phone  # noqa: E402
import measure_s24  # noqa: E402
import onphone  # noqa: E402
import server  # noqa: E402
from tools import phone_session  # noqa: E402

APP, PORT, PAGE, ADB = phone_session.APP, 8800, 8765, Path('C:/platform-tools/adb.exe')
APK = ADB.with_name('bastion-phone-protocol-3.apk')
ON_PHONE = {1, 2}                   # places in the prepared set: satellites 18 and 32; 10 and 27 stay on the computer
SPEED, EVERY_S = 4, 40              # about 6.5 minutes of live running
UNPLUG_AFTER, UNPLUGGED = 150, 20   # seconds
LOG, AUTO, INFO = [], [], {}
LOCK = Path(os.environ['TEMP']) / 'bastion-laptop.lock'       # one heavy run at a time on this laptop
STALE_S, REFRESH_S = 300, 60
RESTORE = '手機要改回來：「開發人員選項」→「撤銷 USB 偵錯授權」、關「USB 偵錯」；「安全性與隱私權」→開回「自動封鎖程式」'
REASONS = dict(INSTALL_FAILED_USER_RESTRICTED='手機不允許安裝（手機跳出詢問時要按允許）', INSTALL_FAILED_VERIFICATION_FAILURE='被手機的安全檢查擋下（要關「自動封鎖程式」）',
               INSTALL_FAILED_INSUFFICIENT_STORAGE='手機空間不足', INSTALL_FAILED_UPDATE_INCOMPATIBLE='手機上已有簽章不同的 BASTION（會先移除再裝）',
               INSTALL_FAILED_VERSION_DOWNGRADE='手機上的 BASTION 版本比較新', timeout='手機超過 180 秒沒回應')


def say(text):
    """One line for the user, also kept in the log."""
    line = f'{time.strftime("%H:%M:%S")}  {text}'; LOG.append(line); sys.__stdout__.write(line + '\n'); sys.__stdout__.flush()
    if LOG.out:
        LOG.out.write(line + '\n'); LOG.out.flush()


class Log(list):
    out = None


LOG = Log()


def enter(text):
    say(text + ' → 然後按 Enter')
    if AUTO:
        time.sleep(3); say('（彩排：自動按 Enter）'); return
    try:
        input()
    except EOFError:
        time.sleep(.5)          # on Windows Ctrl+C ends input() first; the interrupt follows
        raise Stop('沒有人可以按 Enter，先停在這裡') from None


class Stop(Exception):
    """The test cannot go on; the text is the line for the user."""


def adb_server_running():
    try:
        socket.create_connection(('127.0.0.1', 5037), timeout=1).close(); return True
    except OSError:
        return False


class Session:
    """What has to be undone, however the program ends: the phone's settings (said), forward, the adb server, the laptop lock."""

    def __init__(self, lock, marker, out):
        self.lock, self.marker, self.out, self.adb, self.started_adb = lock, marker, out, None, False
        self.locked, self.over, self.once, self.quiet = False, False, threading.Lock(), threading.Event()

    def start(self):
        if self.marker.is_file():
            say('上次沒有正常結束。如果手機還沒改回來、今天又不測：' + RESTORE)
        say('做完或中途放棄（按 Ctrl+C 或關視窗）之後，' + RESTORE)
        told = False
        while True:
            try:
                os.mkdir(self.lock); break
            except FileExistsError:
                try:
                    if time.time() - self.lock.stat().st_mtime > STALE_S:
                        os.rmdir(self.lock); continue
                except OSError:
                    pass
                if not told:
                    say('筆電上有別的計算正在跑：等它結束，這個視窗開著就好（上次直接關了視窗的話，最多等 5 分鐘）'); told = True
                time.sleep(2)
        self.locked = True
        threading.Thread(target=self.refresh, daemon=True).start()
        self.marker.write_text(time.strftime('%Y-%m-%d %H:%M:%S'), encoding='utf-8')

    def refresh(self):
        while not self.quiet.wait(REFRESH_S):
            try:
                os.utime(self.lock)
            except OSError:
                try:
                    os.mkdir(self.lock)         # somebody took it away as stale
                except OSError:
                    pass

    def use(self, adb, was_running):
        self.adb, self.started_adb = adb, not was_running

    def end(self):
        with self.once:                         # a second caller waits until the first is through
            if self.over:
                return
            self.over = True
            if threading.current_thread() is threading.main_thread():
                signal.signal(signal.SIGINT, signal.SIG_IGN)        # a second Ctrl+C must not cut this short
            say('▶▶ ' + RESTORE)
            for args in ([('forward', '--remove', f'tcp:{PORT}')] + ([('kill-server',)] if self.started_adb else []) if self.adb else []):
                try:
                    self.adb(*args)
                except Exception as error:
                    say(f'adb 收尾沒有成功（{error}）：拔掉傳輸線就好')
            self.quiet.set()
            if self.locked:
                try:
                    os.rmdir(self.lock)
                except OSError:
                    pass
                self.locked = False
                try:
                    self.marker.unlink(missing_ok=True)
                except OSError:
                    pass
            say(f'全部結果在 {self.out}')


def keep(out, name, data):
    """A result file; each one says which phone it is from and whether it was a rehearsal."""
    (out/name).write_text(json.dumps(dict(INFO, **data), ensure_ascii=False, indent=1, default=lambda x: x.item()), encoding='utf-8')


class Relay:
    """Rehearsal only: stands for the cable. 127.0.0.1:PORT -> the simulated phone; close() is pulling the plug."""

    def __init__(self, port, target):
        self.open, self.lines = True, []
        self.server = socket.create_server(('127.0.0.1', port))
        threading.Thread(target=self.accept, args=(target,), daemon=True).start()

    def accept(self, target):
        while self.open:
            try:
                a, _ = self.server.accept(); b = socket.create_connection(('127.0.0.1', target))
            except OSError:
                return
            self.lines += [a, b]
            for x, y in ((a, b), (b, a)):
                threading.Thread(target=self.pump, args=(x, y), daemon=True).start()

    def pump(self, x, y):
        try:
            while block := x.recv(1 << 16):
                y.sendall(block)
            y.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    def close(self):
        self.open = False
        for s in [self.server, *self.lines]:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()


class Pretend:
    """Rehearsal only: what adb would answer, including what can be wrong at the start."""

    pretend = True

    def __init__(self, target, fail=None):
        self.asked, self.installed, self.relay, self.target, self.plugged, self.program, self.fail = 0, False, None, target, True, 'adb', fail

    def __call__(self, *args):
        if args[0] == 'devices':
            self.asked += 1; state = None if not self.plugged or self.asked < 2 else 'unauthorized' if self.asked < 3 else 'device'
            return 'List of devices attached\n' + (f'PRETEND\t{state}\n' if state else '')
        if args[0] == 'kill-server':
            say('（彩排）adb kill-server'); return ''
        if args[0] == 'forward':
            if args[1] == '--remove':
                say('（彩排）adb forward --remove'); self.unplug()
            elif not self.relay:
                self.relay = Relay(PORT, self.target)
            return 'ok'
        if args[0] == 'install' and self.fail == 'install':
            return 'Failure [INSTALL_FAILED_VERIFICATION_FAILURE: pretend]'
        if args[0] in ('install', 'uninstall'):
            self.installed = args[0] == 'install'; return 'Success'
        if 'package' in args:
            return f'    versionName=協定 {3 if self.installed else 2}，pretend\n'
        if 'power' in args:
            return 'mWakefulness=Awake'
        if 'window' in args:
            return f'mCurrentFocus=Window{{1 u0 {APP}/.MainActivity}}'
        return 'PRETEND' if 'getprop' in args else 'level: 80' if 'battery' in args else ''

    def unplug(self):
        self.plugged = False
        if self.relay:
            self.relay.close(); self.relay = None


def device_state(adb):
    rows = [x.split('\t') for x in adb('devices').splitlines()[1:] if '\t' in x]
    return 'none' if not rows else 'many' if len(rows) > 1 else rows[0][1].strip()


WAITING = dict(none='找不到手機：請接上傳輸線（已接著沒反應就換一條能傳資料的線；第一次要先在手機關「自動封鎖程式」、開「USB 偵錯」，做完或放棄時改回來）',
               unauthorized='手機還沒授權：看手機畫面，勾「一律允許」再按「允許」', offline='手機離線：拔掉傳輸線再插一次', many='接了不只一支手機或模擬器：只留 S24+')


def wait_device(adb):
    told = None
    while (state := device_state(adb)) != 'device':
        if state != told:
            say(WAITING.get(state, f'手機狀態是 {state}：拔掉傳輸線再插一次')); told = state
        time.sleep(1 if AUTO else 2)


def install(adb):
    """Everything adb says, also what it writes to the error stream."""
    if getattr(adb, 'pretend', False):
        return adb('install', str(APK))
    try:
        done = subprocess.run([adb.program, 'install', str(APK)], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=180)
    except subprocess.TimeoutExpired:
        return 'timeout'
    return done.stdout + done.stderr


def install_app(adb):
    for attempt in range(1, 4):
        say(f'正在安裝 BASTION（第 {attempt}/3 次；手機跳出詢問就按允許）'); answer = install(adb)
        if 'Success' in answer:
            return
        why = next((text for code, text in REASONS.items() if code in answer), '原因看下面原文')
        say(f'安裝失敗：{why}。adb 原文：{" ".join(answer.split()) or "（沒有輸出）"}')
        if 'UPDATE_INCOMPATIBLE' in answer:
            adb('uninstall', APP)
        if attempt < 3:
            enter('解鎖手機，關掉「自動封鎖程式」（做完或放棄時記得開回來）')
    raise Stop('安裝三次都失敗，先停在這裡。請把這個視窗拍給開發的人')


def ready(adb):
    """Cable, authorisation, app of the right version on the screen, forward. -> what is known about the phone."""
    wait_device(adb)
    version = re.search(r'versionName=(.*)', adb('shell', 'dumpsys', 'package', APP))
    if version and not version[1].startswith('協定 3'):
        enter(f'手機上的 BASTION 太舊（{version[1].strip()}）：我會移除後重裝')
        adb('uninstall', APP); version = None
    if not version:
        install_app(adb)
    told, end = None, time.monotonic() + 300
    while True:
        about, todo = phone_session.look_at(adb, lambda commit: None)
        if not todo:
            break
        if todo != told:
            say(' '.join(todo.split())); told = todo
        if time.monotonic() > end:
            raise Stop('等了 5 分鐘手機還沒準備好，先停在這裡。請把這個視窗拍給開發的人')
        time.sleep(2)
    adb('forward', f'tcp:{PORT}', f'tcp:{PORT}')
    for attempt in range(1, 13):
        if name := onphone.who_is_there(port=PORT):
            say(f'手機好了：{about.get("model")}，App {about.get("app")}，電量 {about.get("battery_percent")}%'); INFO['device'] = name
            return dict(about, device=name)
        if attempt % 3 == 0:
            enter('手機上的 BASTION 沒回應：解鎖手機，把 BASTION 關掉再打開')
        time.sleep(2); adb('forward', f'tcp:{PORT}', f'tcp:{PORT}')
    raise Stop('手機上的 BASTION 一直沒回應，先停在這裡。請把這個視窗拍給開發的人')


def app_text(adb):
    return '' if AUTO else phone_session.screen_text(adb)


def check_and_measure(a, adb, out):
    if a.fail == 'error':
        raise RuntimeError('pretend error')
    if a.fail == 'interrupt':
        raise KeyboardInterrupt
    say('第 1 段：同一批影像，手機和電腦比對（約 30 秒，手機放著就好）')
    want = SimpleNamespace(pictures=a.data/'pictures', place=2, stretches=1, seconds=30); d = check.make_images(want)
    computer = check.OnComputer(d['optics'], d['stars'], d['flux'], d['false']); reference = check.run(computer, d, d['stretches'][0])
    while True:
        board = onphone.OnPhone(d['optics'], d['stars'], d['flux'], d['false'], port=PORT, verbose=False); got = check.run(board, d, d['stretches'][0]); state, jobs = board.state, board.jobs; board.close()
        if state == 'ok':
            break
        enter('手機連線斷了（state gone）：看傳輸線與手機畫面'); ready(adb)
    result = dict(check.compare(reference[0], got[0]), jobs=jobs); keep(out, 'check.json', result)
    say('比對：手機和電腦相同' if result['samples_equal'] else '比對：不相同（照樣繼續，結果在 check.json）')
    say('第 2 段：量時間（解壓縮、1 顆與 2 顆衛星，約 20 秒）')
    d = check.make_images(SimpleNamespace(pictures=a.data/'pictures', place=2, stretches=1, seconds=60)); measured = {}
    for key, level, n in (('A_packed_1', 1, 1), ('B_stored_1', 0, 1), ('C_packed_2', 1, 2)):
        wall, jobs, state = measure_s24.one(d, PORT, level, n, True)
        if set(state) != {'ok'}:
            enter('量時間時手機連線斷了（state gone）：看傳輸線與手機畫面'); ready(adb); wall, jobs, state = measure_s24.one(d, PORT, level, n, True)
        measured[key] = dict(wall_s=wall, jobs=jobs, state=state)
        say(f'  {key}：{wall:.1f} 秒，{"好" if set(state) == {"ok"} else "手機沒回應"}')
    time.sleep(2); text = app_text(adb); (out/'phone-screen.txt').write_text(text, encoding='utf-8')
    lines = text.splitlines()
    for m in measured.values():                 # the app lists the newest first: the job line, then its events
        for j in m['jobs']:
            k = next((k for k, x in enumerate(lines) if j['run_id'] in x), None)
            found = k is not None and re.search(r'M1 ([\d.]+) 秒', '\n'.join(lines[k + 1:k + 2]))
            j['phone_m1_s'] = float(found[1]) if found else None
    keep(out, 'measure.json', measured)
    m1 = [measured[k]['jobs'][0].get('phone_m1_s') if measured[k]['jobs'] else None for k in ('A_packed_1', 'B_stored_1')]
    say(f'解壓縮約占 M1 的 {m1[0] - m1[1]:.2f} 秒（M1 {m1[0]:.2f} 秒裡）' if None not in m1 else '手機畫面的 M1 秒數沒讀到（不影響繼續）')


def guide(a, adb, out, finished):
    """Runs beside the page server: unplug once, bring the phone back, say what happens."""
    while (not (E := getattr(live_phone.PhoneEngine, 'instance', None)) or not E.images) and not finished.is_set():
        time.sleep(.5)
    if not E:
        return
    boards = list(E.phones.values()); start = time.perf_counter(); told = 0
    say('即時計算開始了：看瀏覽器。約 2 分半後我會請你拔線，在那之前什麼都不用做')
    while time.perf_counter() - start < a.unplug_after and not finished.is_set():
        if a.fail == 'stop-live' and time.perf_counter() - start > 6:
            signal.raise_signal(signal.SIGINT)
        if any(b.state == 'gone' for b in boards):
            say('手機連線斷了：看傳輸線與手機畫面（我每 10 秒自動重接）'); wait_device(adb); adb('forward', f'tcp:{PORT}', f'tcp:{PORT}'); time.sleep(10)
        if time.perf_counter() - start > told + 30:
            told += 30; say(f'  目前模擬時間 {E.now/3600:.2f} 小時，星表 {len(E.C.X)} 條軌道' if E.now else '  準備中')
        time.sleep(1)
    if finished.is_set():
        say('已經停了，沒做拔線' if E.stop else '影像已經跑完，這次沒做拔線'); return
    say('▶▶ 現在把傳輸線從手機拔掉')
    if AUTO:
        adb.unplug()
    end = time.monotonic() + 60
    while time.monotonic() < end and (device_state(adb) == 'device'):
        time.sleep(1)
    pulled = device_state(adb) != 'device'
    say('看到拔掉了。電腦上的衛星應該繼續跑' if pulled else '沒看到拔線：請拔掉手機端的線')
    end = time.monotonic() + 60
    while time.monotonic() < end and not any(b.state == 'gone' for b in boards) and not finished.is_set():
        time.sleep(1)
    noticed = any(b.state == 'gone' for b in boards); say('程式發現手機不在了' if noticed else '這段時間沒有工作要送，程式還沒發現（不算失敗）')
    time.sleep(UNPLUGGED)
    enter('▶▶ 把傳輸線插回去')
    if AUTO:
        adb.plugged = True
    wait_device(adb); adb('forward', f'tcp:{PORT}', f'tcp:{PORT}'); say('接回來了，等手機補算欠的段落')
    end = time.monotonic() + 90
    while time.monotonic() < end and any(b.state == 'gone' for b in boards) and not finished.is_set():
        time.sleep(1); adb('forward', f'tcp:{PORT}', f'tcp:{PORT}')
    back = not any(b.state == 'gone' for b in boards)
    say('手機回來了。之後什麼都不用做，等影像跑完' if back else '手機還沒回應：看手機上的 BASTION 是否開著（程式會繼續試）')
    keep(out, 'unplug.json', dict(cable_seen_pulled=pulled, program_noticed=noticed, back=back))


def live(a, adb, out, session):
    say('第 3 段：即時計算（4 顆衛星，手機跑 2 顆），約 7 分鐘')
    live_phone.OnPhone = functools.partial(onphone.OnPhone, verbose=False)
    P = live_phone.PhoneEngine; P.on_phone, P.port, P.every_s, P.turns, P.instance = ON_PHONE, PORT, EVERY_S, True, None
    finished = threading.Event(); initial = P.__init__

    def built(self, world, publish, *args, **kwargs):
        def watched(e):
            publish(e)
            if e['type'] == 'end':
                finished.set()
        initial(self, world, watched, *args, **kwargs); P.instance = self

    def end():
        finished.wait(); time.sleep(5); E = P.instance; score = E.score()
        summary = dict(score={k: v for k, v in score.items() if k != 'objects'}, passes=E.passes_said,
                       phone={engine.name(c): dict(jobs=len(b.jobs), pictures=sum(j['images'] for j in b.jobs), megabytes=round(sum(j['up_bytes'] for j in b.jobs)/1e6), owed=b.waiting(), dropped=b.dropped) for c, b in E.phones.items()})
        keep(out, 'live.json', summary)
        (out/'phone-screen-end.txt').write_text(app_text(adb), encoding='utf-8')
        n = [sum(p.get('camera') == c for p in E.passes_said) for c in range(len(E.satellites))]
        say(f'{"你中斷了，到這裡為止" if E.stop else "跑完了"}：各衛星通過次數 {n}（第 2、3 顆在手機），星表 {score["orbits"]} 條軌道，假軌跡 {score["false_tracks"]}，手機欠 {sum(b.waiting() for b in E.phones.values())} 段')

    run_build = live_phone.run.Engine
    live_phone.run.Engine = P; P.__init__ = built
    server.print = live_phone.print = lambda *x, **k: None
    args = ['--pictures', str(a.data/'pictures'), '--prepared', str(a.data/'prepared.pkl'), '--speed', str(a.speed), '--show', '4', '--port', str(PAGE), '--record', str(out/'recording.json'), '--idle', '600']
    if a.rehearse:
        args += ['--state', str(a.data.parent/'rehearsal-state.pkl'), '--max-wall', str(a.max_wall)]
    watched = not a.rehearse or a.browser              # the way of the real test: a page server that stays until the user says so
    if watched:
        threading.Timer(3, look if a.rehearse else functools.partial(webbrowser.open, f'http://127.0.0.1:{PAGE}')).start()
        say(f'瀏覽器會自己打開；沒有的話自己開 http://127.0.0.1:{PAGE}')
    else:
        args += ['--no-page']
    threads = [threading.Thread(target=guide, args=(a, adb, out, finished), daemon=True), threading.Thread(target=end, daemon=True)]
    [t.start() for t in threads]
    if watched:                                         # server.main must be this thread and does not return by itself
        def close():
            threads[1].join(); stopped = P.instance.stop
            if not stopped:
                enter('▶▶ 看完網頁後回到這個視窗')
            session.end(); LOG.out.close(); os._exit(1 if stopped else 0)
        threading.Thread(target=close, daemon=True).start()
    old, sys.argv = sys.argv, [sys.argv[0], *args]
    stdout, sys.stdout = sys.stdout, open(os.devnull, 'w', encoding='utf-8')
    try:
        server.main()
    finally:
        sys.stdout = stdout; sys.argv = old; live_phone.run.Engine = run_build
    threads[1].join(timeout=30)


def look():
    """Rehearsal only: the viewer of the page."""
    import urllib.request
    n = 0
    while True:
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{PAGE}/', timeout=5) as page:
                page.read()
            while True:
                with urllib.request.urlopen(f'http://127.0.0.1:{PAGE}/poll?n={n}', timeout=5) as answer:
                    n = json.loads(answer.read())['n']
                time.sleep(1)
        except OSError:
            time.sleep(1)


def main():
    q = argparse.ArgumentParser(); q.add_argument('--data', type=Path, required=True); q.add_argument('--results', type=Path); q.add_argument('--rehearse', action='store_true')
    q.add_argument('--only', default='check,live'); q.add_argument('--speed', type=float, default=SPEED); q.add_argument('--unplug-after', type=float, default=UNPLUG_AFTER)
    q.add_argument('--max-wall', type=float, default=140.0, help='rehearsal: stop a piece of the live run; the next one goes on'); q.add_argument('--browser', action='store_true')
    q.add_argument('--fail', choices=('install', 'error', 'interrupt', 'stop-live'), help='rehearsal only'); q.add_argument('--adb-running', action='store_true', help='rehearsal only')
    q.add_argument('--lock', type=Path, default=LOCK)
    a = q.parse_args()
    if not a.rehearse:
        a.fail = None
    for stream in (sys.__stdout__, sys.__stderr__):
        stream.reconfigure(errors='replace')
    out = (a.results or a.data.parent/'results')/time.strftime('%m%d-%H%M%S'); out.mkdir(parents=True); LOG.out = open(out/'log.txt', 'w', encoding='utf-8')
    INFO.update(rehearsal=a.rehearse, device=None)
    session = Session(a.lock, a.data.parent/('unfinished-rehearsal' if a.rehearse else 'unfinished'), out)
    try:
        session.start()
        for need in ((a.data/'pictures/meta.json'), a.data/'prepared.pkl', *([] if a.rehearse else [ADB, APK])):
            if not need.is_file():
                raise Stop(f'缺檔案 {need}：請把這行交給開發的人')
        if a.rehearse:
            import sim_native
            AUTO.append(True); threading.Thread(target=sim_native.phone.main, args=(['--port', '8798', '--repeat'],), daemon=True).start()
            adb = Pretend(8798, a.fail); session.use(adb, a.adb_running)
        else:
            running = adb_server_running()              # asked before the first adb command, which would start one
            adb = phone_session.Adb(str(ADB)); session.use(adb, running)
        phone = ready(adb); keep(out, 'phone.json', phone)
        if 'check' in a.only:
            check_and_measure(a, adb, out)
        if 'live' in a.only:
            live(a, adb, out, session)
        return 0
    except Stop as error:
        say(str(error)); return 1
    except KeyboardInterrupt:
        say('你中斷了；再雙擊一次就重新開始'); return 1
    except (Exception, SystemExit) as error:
        say(f'出錯了：{error!r}。把 {out} 整個資料夾交給開發的人，再雙擊一次可重跑'); return 1
    finally:
        session.end()


if __name__ == '__main__':
    raise SystemExit(main())
