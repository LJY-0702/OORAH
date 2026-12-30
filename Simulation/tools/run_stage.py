"""The stage demo in one command: computes live, takes the phone's share or the laptop backup, scores, shows the page.

    python Simulation/tools/run_stage.py --world <designed world folder> [--open]
        [--phone simulated | none | HOST:PORT]    # a phone behind `adb forward` is 127.0.0.1:N
        [--phone-fault slow|disconnect|silent|corrupt|wrong-world]      # rehearse the backup
        [--rehearsal <earlier run folder>]        # compare with it on the results page
        [--engine auto|cpp|python]                # M2 and M3 on the laptop: C++ when it can be loaded (default), or one of them
        [--streaks <folder of build_streak_view.py>]    # adds the streak page (4), made from the same world

Open http://127.0.0.1:8765. Ctrl+C stops this program and only the processes it started. Every start makes a new run folder,
so nothing has to be cleaned up first. Formats and protocol: 02 section 5.
"""
import argparse
import json
from pathlib import Path
import signal
import sys
import threading
import time
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from stage import rehearsal
from stage.control import PHONE_CONFIG, Run
from stage.page import serve
from stage.simulated_phone import FAULTS
from stage.streaks import load as load_streaks
from stage.world import IdealWorld, ImageWorld
from tools.release import check_world
from tools.score_od import DEFAULT_CONFIG


def new_folder(root):
    stamp = time.strftime('%Y%m%d-%H%M%S')
    return next(p for k in range(1000) if not (p := root / (f'{stamp}-{k}' if k else stamp)).exists())


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')        # a console that cannot show Chinese must not end the demo
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--world', type=Path, required=True, help='folder with scenario.json, native/trajectory.bin and measurements/ideal')
    ap.add_argument('--detections', type=Path, help='spots M1 found in images (run_image_chain.py); replaces the noise, seed and hours below')
    ap.add_argument('--noise-arcsec', type=float, default=10.0)
    ap.add_argument('--seed', type=int, default=42, help='of the added angle errors')
    ap.add_argument('--from-hour', type=float, default=0.0)
    ap.add_argument('--to-hour', type=float, default=2.0)
    ap.add_argument('--phone', default='simulated', help='simulated (default), none, or HOST:PORT')
    ap.add_argument('--phone-fault', choices=FAULTS, default='none', help='only for the simulated phone')
    ap.add_argument('--phone-delay', type=float, default=60.0, help='seconds, for --phone-fault slow')
    ap.add_argument('--phone-observers', type=int, nargs='+', help='numbers from 0; default: the one with most short sightings')
    ap.add_argument('--phone-deadline', type=float, default=60.0, help='seconds until the laptop takes over')
    ap.add_argument('--workers', type=int, default=4)
    ap.add_argument('--engine', choices=('auto', 'cpp', 'python'), default='auto', help='M2 and M3 on the laptop; auto: C++, or Python when that cannot be loaded')
    ap.add_argument('--config', type=Path, default=DEFAULT_CONFIG, help='limits and targets of the scoring')
    ap.add_argument('--phone-config', type=Path, default=PHONE_CONFIG, help='how far the phone may differ from the laptop')
    ap.add_argument('--rehearsal', type=Path)
    ap.add_argument('--streaks', type=Path, help='pictures of build_streak_view.py for the same world; adds a fourth page')
    ap.add_argument('--output-root', type=Path, default=ROOT / 'outputs' / 'stage')
    ap.add_argument('--port', type=int, default=8765, help='of the page')
    ap.add_argument('--open', action='store_true', help='open the page in the default browser')
    ap.add_argument('--exit-when-done', action='store_true', help='for rehearsals without audience')
    ap.add_argument('--release', type=Path, help='release record of the lab job; only for sealed seeds')
    a = ap.parse_args(argv)
    check_world(a.world / 'scenario.json', a.release)
    address = None
    if a.phone not in ('simulated', 'none'):
        host, _, port = a.phone.rpartition(':')
        if not (host and port.isdigit()):
            ap.error('--phone 要寫 simulated、none 或 主機:埠')
        address = host, int(port)
    if a.phone != 'simulated' and a.phone_fault != 'none':
        ap.error('--phone-fault 只能用在模擬手機')
    if a.workers < 1 or a.phone_deadline <= 0:
        ap.error('--workers 至少 1，--phone-deadline 要大於 0')

    def tell(text):
        print(text, flush=True)

    try:
        world = ImageWorld(a.world, a.detections) if a.detections else IdealWorld(a.world, a.noise_arcsec, a.seed, a.from_hour, a.to_hour)
        limits = json.loads(a.config.read_text(encoding='utf-8'))['limits']
        if a.rehearsal:         # now, not after minutes of computing in front of the audience
            rehearsal.check(a.rehearsal, world, limits)
        phone = sorted(set(a.phone_observers or [world.busiest()]))
        if not (0 <= phone[0] and phone[-1] < world.n_observers and len(phone) < world.n_observers):
            raise ValueError(f'觀測者編號是 0 到 {world.n_observers - 1}，而且至少要留一顆給筆電')
        view = world.view(phone[0], phone)
        images = world.phone_images(phone)
        if images:
            world.label += f'；手機收到同樣的影像（每秒 {world.rate_hz:g} 張），自己跑 M1'
        streaks = load_streaks(a.streaks, world.scenario) if a.streaks else None
        run = Run(world, new_folder(a.output_root), phone, ['--fault', a.phone_fault, '--delay', a.phone_delay] if a.phone == 'simulated' else None,
                  address, a.phone_deadline, a.workers, a.config, a.rehearsal, tell, a.phone_config, engine=a.engine)
    except (OSError, ValueError, KeyError) as error:
        print(f'錯誤：{error}', file=sys.stderr)
        return 1
    try:
        server = serve(run, view, a.port, streaks)
    except OSError as error:
        print(f'錯誤：埠 {a.port} 不能用（{error}）。先停止另一個展示程式，或用 --port 換一個', file=sys.stderr)
        return 1

    def interrupt(*_):
        raise KeyboardInterrupt
    for name in ('SIGTERM', 'SIGBREAK'):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), interrupt)
    try:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f'http://127.0.0.1:{server.server_address[1]}/'
        tell(f'投影頁：{url}')
        tell(f'執行資料夾：{run.folder}')
        tell('手機收到影像，跑 M1、M2、M3' if images else '手機收到光點，跑 M2、M3')
        try:
            run.start()
        except OSError as error:
            print(f'錯誤：不能寫入輸出資料夾 {run.folder}（{error.strerror}）。用 --output-root 換一個', file=sys.stderr)
            return 1
        if a.open:
            webbrowser.open(url)
        while not run.finished.wait(0.5):
            pass
        failed = run.state()['error'] is not None
        if not a.exit_when_done:
            tell('按 Ctrl+C 結束')
            while True:
                time.sleep(0.5)
    except KeyboardInterrupt:
        tell('正在停止')
        failed = run.state()['error'] is not None or not run.finished.is_set()
    finally:
        run.stop()
        server.shutdown()
        server.server_close()
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
