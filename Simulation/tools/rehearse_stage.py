"""Rehearse the stage N times in a row, once with the phone lost half way, and keep the times and all numbers (V2-10).

    python -B Simulation/tools/rehearse_stage.py --world <world> --detections <images>/noisy/detections.npz --output <new folder>
        [--runs 5] [--lost-run 3] [--phone simulated | HOST:PORT] [-- options of run_stage.py]

Every run is a fresh run_stage.py, followed over its page as a browser does and stopped as with Ctrl+C. The simulated phone leaves by
itself; with a real one this program says when to pull the cable, and waits for Enter before the next run.

A run passes when it reaches a score, ends cleanly and used the share it should: the phone's, or in the lost run the laptop's.
Exit code 0: all passed. The scores are recorded, not judged. <output>/rehearsal.json (bastion.stage-rehearsal/1) is written after
every run; the run folders are next to it.
"""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # embedded Python ignores the script folder
from adapter.provenance import git_state
from od import native

SCHEMA = 'bastion.stage-rehearsal/1'
PAGE, FOLDER = '投影頁：', '執行資料夾：'        # how run_stage.py names them
POLL_S = 0.2


def play(options, limit_s=600, on_state=None):
    """One run of run_stage.py: dict(seen: states of the page when polled, times: when, folder, total_s, alive: still serving after the result, code)."""
    group = dict(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == 'nt' else {}
    program = subprocess.Popen([sys.executable, '-X', 'utf8', '-B', str(ROOT / 'tools' / 'run_stage.py'), *map(str, options)],
                               stdout=subprocess.PIPE, encoding='utf-8', errors='replace', **group)
    told, seen, times, begin = {}, [], [], time.monotonic()

    def listen():
        for line in program.stdout:
            for name in (PAGE, FOLDER):
                if line.startswith(name):
                    told[name] = line.removeprefix(name).strip()
    threading.Thread(target=listen, daemon=True).start()
    try:
        while program.poll() is None and time.monotonic() - begin < limit_s:
            try:
                with urllib.request.urlopen(told[PAGE] + 'state', timeout=5) as answer:
                    seen.append(json.loads(answer.read()))
            except (KeyError, OSError):        # not serving yet
                time.sleep(POLL_S)
                continue
            times.append(time.monotonic() - begin)
            if on_state:
                on_state(seen[-1])
            if seen[-1]['result'] or seen[-1]['error']:
                break
            time.sleep(POLL_S)
        total = time.monotonic() - begin
        time.sleep(1)
        alive = program.poll() is None
    finally:
        if program.poll() is None:
            program.send_signal(signal.CTRL_BREAK_EVENT if os.name == 'nt' else signal.SIGTERM)
        try:
            code = program.wait(30)
        except subprocess.TimeoutExpired:
            program.kill()
            code = program.wait()
    return dict(seen=seen, times=times, folder=told.get(FOLDER), total_s=round(total, 1), alive=alive, code=code)


def engines_text(engines):
    """Which version of M2 and M3 each share used, and why when Python stood in for C++."""
    name = dict(standby='備援', laptop='筆電')
    return '、'.join(f'{name.get(k, k)} {"C++" if v["engine"] == "cpp" else "Python"} 版' + (f'（代替 C++：{native.short_reason(v["note"])}）' if v['note'] else '')
                    for k, v in (engines or {}).items())


def record(run, lost):
    """What is kept of a run."""
    def read(name):
        path = Path(run['folder'] or '') / name
        return json.loads(path.read_text(encoding='utf-8')) if run['folder'] and path.is_file() else None
    last, stage, score = run['seen'][-1] if run['seen'] else {}, read('stage.json') or {}, read('result/score.json')
    return dict(folder=Path(run['folder']).name if run['folder'] else None, phone_to_be_lost=lost, total_s=run['total_s'], wall_s=stage.get('wall_s'), share_from=stage.get('share_from'), lost=stage.get('lost'),
                device=stage.get('device'), engines=stage.get('engines'), phone_vs_laptop=stage.get('phone_vs_laptop'), compared_with_first=stage.get('rehearsal'), shown=bool(last.get('result')), error=last.get('error'),
                ended_cleanly=run['alive'] and run['code'] == 0, score=score and {k: v for k, v in score.items() if k != 'provenance'})


def problems(x, lost):
    """Why a recorded run does not pass; empty when it does."""
    out = []
    if x['error'] or not x['shown'] or x['score'] is None:
        out.append(f'沒有走到成績（{x["error"] or "頁面沒有顯示成績"}）')
    if not x['ended_cleanly']:
        out.append('沒有正常結束')
    if x['share_from'] != ('standby' if lost else 'phone'):
        out.append('應該改用筆電備援，卻沒有' if lost else f'沒有用手機的結果（{x["lost"]}）')
    return out


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')
    argv = list(sys.argv[1:] if argv is None else argv)
    cut = argv.index('--') if '--' in argv else len(argv)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--world', type=Path, required=True)
    ap.add_argument('--detections', type=Path, required=True, help='spots M1 found in images (run_image_chain.py, run_small_chain.py)')
    ap.add_argument('--output', type=Path, required=True, help='must not exist')
    ap.add_argument('--runs', type=int, default=5)
    ap.add_argument('--lost-run', type=int, default=3, help='which run loses the phone, from 1; 0: none')
    ap.add_argument('--phone', default='simulated', help='simulated (default) or HOST:PORT')
    ap.add_argument('--port', type=int, default=8765, help='of the page')
    ap.add_argument('--workers', type=int, default=2)
    ap.add_argument('--limit', type=float, default=1800, help='seconds; a run that takes longer is stopped and does not pass')
    a = ap.parse_args(argv[:cut])
    if a.runs < 1 or not 0 <= a.lost_run <= a.runs:
        ap.error('--runs 至少 1，--lost-run 要在 0 到 --runs 之間')
    if a.output.exists():
        ap.error(f'{a.output} 已經存在，換一個新的資料夾')
    a.output.mkdir(parents=True)
    real, runs, first = a.phone != 'simulated', [], None
    about = dict(schema=SCHEMA, provenance=git_state(ROOT.parent), world=a.world.name, phone=a.phone, planned_runs=a.runs, lost_run=a.lost_run)
    for n in range(1, a.runs + 1):
        lost, told = n == a.lost_run, []
        options = ['--world', a.world, '--detections', a.detections, '--phone', a.phone, '--port', a.port, '--workers', a.workers, '--output-root', a.output / 'runs', *argv[cut + 1:]]
        if lost and not real:
            options += ['--phone-fault', 'disconnect']
        if first:
            options += ['--rehearsal', first]

        def pull(state):
            if not told and '計算中' in state['texts']['phoneState']:
                told.append(print('>>> 現在拔掉手機的傳輸線', flush=True))
        print(f'第 {n} / {a.runs} 次' + ('（中途失去手機）' if lost else ''), flush=True)
        run = play(options, a.limit, on_state=pull if lost and real else None)
        x = record(run, lost)
        x['problems'] = problems(x, lost)
        runs.append(x)
        if first is None and x['score']:
            first = run['folder']
        (a.output / 'rehearsal.json').write_text(json.dumps(dict(about, passed=len(runs) == a.runs and not any(y['problems'] for y in runs), runs=runs), ensure_ascii=False, indent=1, allow_nan=False), encoding='utf-8')
        s = x['score']
        numbers = f'找到 {s["found"]}/{s["eligible"]}，位置誤差中位數 {s["error_median"]["pos_err_m"]} 公尺' if s else '沒有成績'
        print(f'  {x["total_s"]:.0f} 秒，用{"手機" if x["share_from"] == "phone" else "筆電備援"}的結果；{numbers}；' + ('通過' if not x['problems'] else '沒通過：' + '、'.join(x['problems'])), flush=True)
        if x['engines']:
            print(f'  M2、M3：{engines_text(x["engines"])}', flush=True)
        if lost and real and n < a.runs:
            input('接回手機、重新打開手機程式並重做 adb forward，好了按 Enter ')
    good = sum(not x['problems'] for x in runs)
    print(f'{good}/{a.runs} 次通過：{a.output / "rehearsal.json"}')
    return 0 if good == a.runs else 1


if __name__ == '__main__':
    raise SystemExit(main())
