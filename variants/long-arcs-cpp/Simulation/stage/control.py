"""One run of the stage demo: who computes what, in which order, and what happens when the phone does not deliver.

The run folder is new every time:
  phone/tracks.bin     what the phone sent, also when it was refused
  standby/  laptop/    M2 and M3 on the laptop: the phone's observers (first, to check the phone's file against), then the others
  result/              joined tracks.bin, catalogue.json, score.json
  stage.json           whose share was used, why, comparisons, times; written before the scoring
  log.txt              output of all child processes; of their progress only the end of each stage
"""
from collections import deque
import json
from pathlib import Path
import shutil
import threading
import time

from adapter.provenance import PROGRESS_END, ProgressBar, read_progress
from od import data
from stage import phone, rehearsal
from stage.compare import compare_tracks, load_tolerance
from stage.processes import Child

ROOT = Path(__file__).resolve().parents[1]
RUN_OD, SCORE_OD = ROOT / 'tools' / 'run_od.py', ROOT / 'tools' / 'score_od.py'
SIMULATED_PHONE = Path(__file__).with_name('simulated_phone.py')
SCHEMA = 'bastion.stage-run/1'
PHONE_CONFIG = ROOT / 'contracts' / 'stage-default.json'
# Percentage at the end of each step; about the share of the wall time on the 50-observer world with the C++ core.
STEPS = {'standby': (1, 5, '筆電計算手機那一份，當作備援'), 'laptop': (5, 9, '筆電計算其餘觀測者（M2、M3）'),
         'wait': (9, 10, '等待手機的結果'), 'join': (10, 97, '合併所有觀測者，算出目錄（M4、M5）'), 'score': (97, 99, '和真實軌道比對，計算成績')}


ENGINES = dict(cpp='C++ 版', python='Python 版')


class Stopped(Exception):
    pass


class Console:
    """Writes messages and progress in one thread of its own, in order. A console that takes no output for a while (Windows stops it while
    text is selected) then delays nobody. What waits stays short: progress replaces the progress waiting just before it."""

    def __init__(self, tell, progress):
        self.write = dict(message=tell, progress=progress)
        self.items, self.ready, self.closed = deque(), threading.Condition(), False
        self.thread = threading.Thread(target=self._work, name='stage console', daemon=True)

    def put(self, kind, *what):
        with self.ready:
            if kind == 'progress' and self.items and self.items[-1][0] == 'progress':
                self.items.pop()
            self.items.append((kind, what))
            self.ready.notify()

    def close(self, seconds):
        """Lets the thread end after what still waits, and waits for that at most so long."""
        with self.ready:
            self.closed = True
            self.ready.notify()
        self.thread.join(seconds)

    def _work(self):
        while True:
            with self.ready:
                while not self.items and not self.closed:
                    self.ready.wait()
                if not self.items:
                    return
                kind, what = self.items.popleft()
            self.write[kind](*what)         # may take any time, so no lock is held here


class Run:
    """start() returns at once; `state()` is what the page shows; stop() ends only processes of this run."""

    def __init__(self, world, folder, phone_observers, simulated=None, address=None, deadline_s=60.0, workers=4, config=None, rehearsal=None, tell=print,
                 phone_config=PHONE_CONFIG, progress=None, engine='python'):
        """simulated: arguments for the simulated phone; address: (host, port) of a phone; neither: no phone, backup from the start.
        tell: gets messages; progress: gets (stage, done, total, note), default the project's progress line.
        engine: of M2 to M5 on the laptop, as in run_od.py."""
        self.world, self.folder, self.chosen = world, Path(folder), sorted(phone_observers)
        self.simulated, self.address, self.deadline_s = simulated, address, deadline_s
        self.workers, self.config, self.rehearsal = workers, config, rehearsal
        self.console = Console(tell, progress or ProgressBar().update)      # a bar of its own: several runs may be active at once
        self.lock, self.children, self.link, self.stopping = threading.RLock(), [], None, False
        self.tolerance = load_tolerance(phone_config)
        self.engine, self.engines = engine, {}      # wanted; for each share the one that ran, and why it is not the C++ core
        self.lost = None                # why the phone's share is taken from the backup
        self.versus = None              # comparison of the phone's file with the backup
        self.standby_ended, self.standby_error = threading.Event(), None
        self.wall, self.started, self.finished = {}, time.monotonic(), threading.Event()
        self._state = dict(run_id=self.folder.name, percent=0, step='準備資料', phone=dict(status='connecting', device=None, done=0, total=None, candidates=None),
                           tracklets=None, catalogue_ready=False, score_ready=False, error=None)
        self.thread = threading.Thread(target=self._guarded, daemon=True)

    def start(self):
        self.folder.mkdir(parents=True)
        self.log = (self.folder / 'log.txt').open('w', encoding='utf-8', errors='backslashreplace')
        self.console.thread.start()
        self.thread.start()

    def state(self):
        with self.lock:
            return dict(self._state, phone=dict(self._state['phone']), lost=self.lost)

    def stop(self):
        with self.lock:
            self.stopping = True
            children = list(self.children)
        if self.link:
            self.link.close()
        for child in children:
            child.stop()
        if self.thread.ident:
            self.thread.join(20)

    # --- helpers ---
    def _set(self, **changes):
        with self.lock:
            self._state.update(changes)

    def _percent(self, step, fraction):
        start, end, text = STEPS[step]
        if step == 'laptop' and 'standby' in self.engines:
            text += f'，{ENGINES[self.engines["standby"]["engine"]]}'
        with self.lock:
            percent = max(self._state['percent'], int(start + (end - start) * min(1.0, fraction)))
            self._state.update(percent=percent, step=text)
            self.console.put('progress', '展示計算', percent, 100, text)

    def _say(self, text):
        self.console.put('message', text)

    def _launch(self, script, *args):
        with self.lock:
            if self.stopping:
                raise Stopped
            child = Child(script, *args)
            self.children.append(child)
            return child

    def _tool(self, step, script, *args, first=0):
        """Runs one tool to its end. Its progress goes from `first` to 100 %."""
        begin, last = time.monotonic(), ''
        self._percent(step, 0)
        child = self._launch(script, *args)
        for line in child.lines:
            seen = read_progress(line)
            if seen is None or seen[1]:
                self._write(step, line.removeprefix(PROGRESS_END))
            if seen:
                self._percent(step, (seen[0] - first) / (100 - first))
            elif line.strip():
                last = line.strip()
        code = child.wait()
        child.stop()
        if self.stopping:
            raise Stopped
        if code:
            raise RuntimeError(f'{STEPS[step][2]}失敗：{last}')
        self.wall[step] = round(time.monotonic() - begin, 2)

    def _write(self, source, text):
        with self.lock:
            if not self.log.closed:
                self.log.write(f'[{time.monotonic() - self.started:7.2f} {source}] {text.rstrip()}\n')
                self.log.flush()

    # --- the phone ---
    def _phone(self, job, payload, observers):
        begin = time.monotonic()
        try:
            if self.simulated is not None:
                child = self._launch(SIMULATED_PHONE, *self.simulated)
                port = next(iter(child.lines), '').split()
                if port[:1] != ['port']:
                    raise phone.PhoneLost('模擬手機沒有啟動')
                threading.Thread(target=lambda: [self._write('phone', x) for x in child.lines], daemon=True).start()
                address = '127.0.0.1', int(port[1])
            elif self.address:
                address = self.address
            else:
                raise phone.PhoneLost('這次沒有接手機')
            self.link = phone.SocketLink(*address)

            def report(**news):
                with self.lock:
                    self._state['phone'].update(status='computing', **news)
            content = phone.fetch(self.link, job, payload, self.deadline_s, report, job['images'] and self.world.phone_images(self.chosen))
            path = self.folder / 'phone' / 'tracks.bin'
            path.parent.mkdir()
            path.write_bytes(content)
            count = phone.check_tracks(path, job, payload, observers, self.tolerance['observer_position_m'])
            self.wall['phone'] = round(time.monotonic() - begin, 2)
            candidates = sum(len(c.chi2) for c in data.read_tracks(path)[1])
            with self.lock:
                self._state['phone'].update(status='returned', done=count, total=count, candidates=candidates)
            self.standby_ended.wait()
            if self.stopping:
                return
            if self.standby_error is None:
                self.versus = compare_tracks(path, self.folder / 'standby' / 'tracks.bin', self.tolerance)
                if self.versus['problem']:
                    raise phone.PhoneLost(self.versus['problem'])
            with self.lock:
                self._state['phone']['status'] = 'done'
            self._say(f'手機完成：{count} 段短軌跡')
        except Stopped:
            return
        except Exception as error:      # whatever goes wrong with the phone, the laptop takes over
            if self.stopping:
                return
            with self.lock:
                self.lost = str(error) if isinstance(error, phone.PhoneLost) else f'手機連線程式錯誤：{phone.clean(error, 80)}'
                self._state['phone']['status'] = 'lost'
            self._write('phone', f'lost: {error!r}')
            self._say(f'筆電備援：{self.lost}')
        finally:
            self.wall.setdefault('phone', round(time.monotonic() - begin, 2))
            if self.link:
                self.link.close()

    # --- the run ---
    def _guarded(self):
        try:
            self._execute()
            self._set(percent=100, step='完成', score_ready=True)
            self.console.put('progress', '展示計算', 100, 100)
            self._say(f'完成：{self.folder / "result"}')
        except Stopped:
            self._set(step='已停止', error='控制程式已停止這次計算')
        except Exception as error:
            self._set(error=f'{error}（紀錄：{self.folder / "log.txt"}）')
            self._write('control', repr(error))
            self._say(f'錯誤：{error}')
        finally:
            for child in self.children:
                child.stop()
            with self.lock:
                self.log.close()
            self.console.close(2)
            self.finished.set()

    def _execute(self):
        job, payload, observers = self.world.phone_input(self.chosen)
        job['run_id'] = self.folder.name
        waiting = threading.Thread(target=self._phone, args=(job, payload, observers), daemon=True)
        waiting.start()
        others = [k for k in range(self.world.n_observers) if k not in self.chosen]

        def share(step, observers):
            self._tool(step, RUN_OD, *self.world.od_arguments(), '--observers', *observers, '--tracks-only', '--workers', self.workers,
                       '--engine', self.engine, '--output', self.folder / step)
            made = json.loads((self.folder / step / 'timing.json').read_text(encoding='utf-8'))
            self.engines[step] = dict(engine=made['engine'], note=made['engine_note'])
            if made['engine_note']:
                self._say(f'C++ 核心不能用，筆電改用 Python 版：{made["engine_note"]}')
        try:
            share('standby', self.chosen)
        except (RuntimeError, OSError) as error:        # the phone may still deliver
            self.standby_error = str(error)
            self._write('standby', repr(error))
            self._say(f'備援沒有算成：{error}')
        finally:
            self.standby_ended.set()
        share('laptop', others)
        self._percent('wait', 0)
        waiting.join()
        if self.stopping:
            raise Stopped
        if self.lost and self.standby_error:
            raise RuntimeError(f'手機的結果不能用（{self.lost}），備援也沒有算成：{self.standby_error}')
        used, result = 'standby' if self.lost else 'phone', self.folder / 'result'

        def join():
            parts = [self.folder / name / 'tracks.bin' for name in ('laptop', used)]
            self._set(tracklets=sum(len(data.read_tracks(p)[0]) for p in parts))
            self._tool('join', RUN_OD, '--tracks', *parts, '--workers', self.workers, '--engine', self.engine, '--output', result, first=40)
        try:
            join()
        except RuntimeError as error:       # the backup may still give a result
            if used == 'standby' or self.standby_error or result.exists():
                raise
            with self.lock:
                self.lost = '用手機的結果合併失敗'
                self._state['phone']['status'] = 'lost'
            self._write('join', repr(error))
            self._say(f'筆電備援：{self.lost}')
            used = 'standby'
            join()
        record = dict(schema=SCHEMA, run_id=self.folder.name, input=self.world.label, phone_observers=self.chosen, phone_images=job['images'] and job['images']['count'], share_from=used, lost=self.lost, engines=self.engines,
                      device=self._state['phone']['device'], phone_vs_laptop=self.versus,
                      standby_error=self.standby_error, phone_tolerance=self.tolerance, rehearsal=self._rehearsal(result), wall_s=dict(self.wall))
        (self.folder / 'stage.json').write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding='utf-8')
        self._set(catalogue_ready=True)
        shutil.copyfile(self.config, self.folder / 'scoring.json')
        self._tool('score', SCORE_OD, '--run', result, *self.world.score_arguments(), '--config', self.folder / 'scoring.json')

    def _rehearsal(self, result):
        if not self.rehearsal:
            return None
        try:
            return rehearsal.compare(result, self.rehearsal)
        except (OSError, ValueError, KeyError) as error:
            return dict(folder=Path(self.rehearsal).name, error=str(error))
