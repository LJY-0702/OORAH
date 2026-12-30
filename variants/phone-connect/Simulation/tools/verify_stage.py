"""Stage demo (Simulation/stage) on a small synthetic world: link, faults, backup, page, clean stop. No git-ignored inputs.

The rehearsal on a designed world, through run_stage.py, is verify_stage_rehearsal.py.
"""
from concurrent.futures import ThreadPoolExecutor
import copy
import dataclasses
import hashlib
from html.parser import HTMLParser
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')     # many small processes at once; halves the time, same results

import numpy as np

from adapter.provenance import read_progress, sha256_file
from blocks.trajectory_reader import TrajectoryReader, write_trajectory
from od import data, m3
from stage import page, phone, rehearsal
from stage.compare import _candidates, compare_runs, compare_tracks, load_tolerance
from stage.control import PHONE_CONFIG, Run, SIMULATED_PHONE, STEPS
from stage.processes import Child
from stage.simulated_phone import DEVICE
from stage.world import IdealWorld
from tools import run_phone_test, run_stage, score_od
from tools.verify_od_chain import HOURS, IDS, N_OBSERVERS, NOISE_ARCSEC, STEP, call, make_world, raises, words_in_code

HIDDEN = ('truth', 'instance_id', 'measurement_id', 'elements', 'prototype', 'scoring')
SLEEPER = '''import subprocess, sys, time
if len(sys.argv) == 2:
    subprocess.Popen([sys.executable, __file__, sys.argv[1], 'child'])
    print('started', flush=True)
    time.sleep(60)
while True:
    open(sys.argv[1], 'a').write('.')
    time.sleep(0.05)
'''


def stage_world(root, like=None):
    """The world of verify_od_chain in the folder layout of a designed world, with the fields the page needs.

    like: an existing one to copy without anything that tells the answer: no truth files, ids and target states."""
    if like:
        shutil.copytree(like, root)
        states = np.array(TrajectoryReader(like / 'native' / 'trajectory.bin').states)
        states[:, :len(IDS)] = np.nan
        write_trajectory(root / 'native' / 'trajectory.bin', states, STEP, STEP * (len(states) - 1))
        for path in (root / 'measurements' / 'ideal').glob('truth-*.npz'):
            path.unlink()
        scenario = dict(json.loads((root / 'scenario.json').read_text(encoding='utf-8')), objects=[{}] * len(IDS))
    else:
        make_world(root)
        (root / 'native').mkdir()
        (root / 'measurements').mkdir()
        (root / 'ideal').rename(root / 'measurements' / 'ideal')
        (root / 'trajectory.bin').rename(root / 'native' / 'trajectory.bin')
        scenario = json.loads((root / 'scenario.json').read_text(encoding='utf-8'))
        scenario.update(epoch_utc='2026-10-12T00:00:00Z', observers=[dict(observer_id=f's{k}', camera=dict(width=1024, height=1024)) for k in range(N_OBSERVERS)])
    (root / 'scenario.json').write_text(json.dumps(scenario), encoding='utf-8')
    for path in (root / 'measurements' / 'ideal').glob('l1-*.npz'):
        with np.load(path) as z:
            columns = dict(z)
        if like:
            del columns['measurement_id']
        across = (columns['frame'] % 200) * 5.0
        np.savez(path, **dict(columns, u_px=across, v_px=1000 - across))
    return IdealWorld(root, NOISE_ARCSEC, 3, 0.0, HOURS)


class Page(HTMLParser):
    """Ids of the page, and the text inside each element that has one."""

    def __init__(self, text):
        super().__init__()
        self.open, self.text = [], {}
        self.feed(text)

    def handle_starttag(self, tag, attributes):
        name = dict(attributes).get('id')
        if name:
            self.text[name] = ''
        if tag not in ('meta', 'link', 'br', 'input'):
            self.open.append(name)

    def handle_endtag(self, tag):
        self.open.pop()

    def handle_data(self, text):
        if self.open and self.open[-1]:
            self.text[self.open[-1]] += text


def follow(run, port_of):
    """Runs to the end; returns every different state the page got over HTTP."""
    server = page.serve(run, dict(spots=[]), 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port_of[run] = server.server_address[1]
    seen = []

    def look():
        with urllib.request.urlopen(f'http://127.0.0.1:{port_of[run]}/state', timeout=10) as answer:
            s = json.loads(answer.read())
        if not seen or seen[-1] != s:
            seen.append(s)
    run.start()
    while not run.finished.wait(0.1):
        look()
    look()
    server.shutdown()
    server.server_close()
    return seen


class Replay(Run):
    """The real control program and link, but the tools are replaced by the files of an earlier run, so it takes no time.

    `broken`: steps that fail. `joined`: the tracks files given to M4 and M5."""

    earlier, broken, joined = None, (), None

    def _tool(self, step, script, *args, **_):
        if step in self.broken:
            raise RuntimeError(f'{step} broken for the test')
        if step == 'join':
            self.joined = [Path(a).parent.name for a in args if str(a).endswith('tracks.bin')]
        if step != 'score':
            name = 'result' if step == 'join' else step
            shutil.copytree(self.earlier / name, self.folder / name)


class Choosy(Replay):
    """M4 cannot use the phone's file, for a reason no check has foreseen."""

    def _tool(self, step, script, *args, **kw):
        if step == 'join' and any(Path(a).parent.name == 'phone' for a in args if str(a).endswith('tracks.bin')):
            raise RuntimeError('join broken by the phone')
        super()._tool(step, script, *args, **kw)


class Chatty(Replay):
    """Reports its progress a thousand times per step."""

    def _tool(self, step, script, *args, **kw):
        for k in range(1000):
            self._percent(step, k / 1000)
        super()._tool(step, script, *args, **kw)


def handset(answer):
    """A phone in this process. answer(send, job, payload) talks to the laptop; returns the address."""
    server = socket.create_server(('127.0.0.1', 0))

    def serve():
        with server:
            line, _ = server.accept()
        stream = line.makefile('rb')

        def send(message, content=b''):
            line.sendall((message if isinstance(message, bytes) else json.dumps(message).encode()) + b'\n' + content)
        job = json.loads(stream.readline())
        try:
            answer(send, job, stream.read(job['bytes']))
            line.shutdown(socket.SHUT_WR)
            stream.read()
        except OSError:
            pass
        line.close()
    threading.Thread(target=serve, daemon=True).start()
    return server.getsockname()


def phone_test(world, tmp):
    """run_phone_test.py against the simulated phone; the pulled cable is the end of its process. Returns (exit code, output, result.json)."""
    def start(port=0):
        child = Child(SIMULATED_PHONE, '--port', port, '--repeat')
        return child, int(next(child.lines).split()[1])
    (child, port), pulled, children = start(), tmp / 'pulled', []
    children.append(child)

    def cable():
        while not pulled.exists():
            if ended.wait(0.05):
                return
        child.stop()
        if not ended.wait(1):
            children.append(start(port)[0])
    ended = threading.Event()
    hand = threading.Thread(target=cable, daemon=True)
    hand.start()
    try:
        code, out = call(run_phone_test.main, '--world', world, '--observers', 0, '--to-hour', HOURS, '--minutes', 0.05, '--address', f'127.0.0.1:{port}',
                         '--unplug', f'echo x> "{pulled}"', '--output', tmp / 'phone test')
    finally:
        ended.set()
        hand.join()
        for c in children:
            c.stop()
    return code, out, json.loads((tmp / 'phone test' / 'result.json').read_text(encoding='utf-8'))


def unfit_orbits(check, standby, tolerance, tmp):
    """A tracklet that no orbit fits: a last-bit change of the input is no reason to refuse the phone, but it is recorded. A wrong answer still is one."""
    tracklets, candidates = list(standby[0]), list(standby[1])
    x = tracklets[0]
    side = np.cross(x.u, x.u[-1] - x.u[0])
    u = x.u + 3000 * x.sigma[:, None] * np.sin(np.arange(len(x.t)))[:, None] * side / np.linalg.norm(side, axis=1)[:, None]        # no orbit moves like this
    bent = dataclasses.replace(x, u=u / np.linalg.norm(u, axis=1)[:, None])
    rng = np.random.default_rng(1)
    nudged = [dataclasses.replace(bent, u=np.nextafter(bent.u, rng.choice([-2.0, 2.0], bent.u.shape))) for _ in range(6)]
    own, *others = m3.find_candidates([bent, *nudged], workers=1)
    excess = own.chi2[0] / (2 * len(x.t) - 6)

    def compare(tracklet, found, more=candidates[1:], limits=tolerance):
        for name, t, c in (('own', bent, own), ('phone', tracklet, found)):
            data.write_tracks(tmp / f'unfit {name}.bin', [t, *tracklets[1:]], [c, *(candidates[1:] if name == 'own' else more)], {})
        return compare_tracks(tmp / 'unfit phone.bin', tmp / 'unfit own.bin', limits)
    seen = [compare(t, c) for t, c in zip(nudged, others)]
    seen.append(compare(bent, dataclasses.replace(own, chi2=own.chi2 + 0.07)))      # as much as it moved on real spots of M1
    check('phone: where no orbit fits, the last bit of the input does not refuse it', excess > 1e4 and all(s['problem'] is None for s in seen),
          f'excess {excess:.1e}, {[s["problem"] for s in seen]}')
    check('  and the difference is recorded', all(s.get('unfit', {}).get('tracklets') == 1 for s in seen) and abs(seen[-1]['unfit']['largest']['candidate_chi2'] - 0.07) < 1e-3, str(seen[-1]))
    none = dataclasses.replace(own, states=own.states[:0], covs=own.covs[:0], chi2=own.chi2[:0])
    check('  also when its candidates are gone', compare(bent, none)['problem'] is None)
    broken = dataclasses.replace(own, covs=own.covs + 1e30 * (1 - np.eye(6)))
    check('  but impossible numbers are refused', compare(bent, broken)['problem'])
    gone = [dataclasses.replace(c, states=c.states[:0], covs=c.covs[:0], chi2=c.chi2[:0]) for c in candidates[1:]]
    one, all_gone = compare(bent, own, [gone[0], *candidates[2:]]), compare(bent, own, gone)
    check('phone: a lost orbit that did fit is refused, with the count', len(gone) > 1 and '有 1 段' in str(one['problem']) and one['largest'].get('candidate_missing') == 1
          and f'有 {len(gone)} 段' in str(all_gone['problem']), f'{one} {all_gone}')
    allowed = compare(bent, own, [gone[0], *candidates[2:]], dict(tolerance, candidate_missing=1))
    text = page.against_laptop(allowed)
    check('  allowed by the user, the page says how many fit and does not say all', allowed['problem'] is None and '都符合' not in text and '1 段手機沒有候選軌道' in text
          and f'{len(gone) - 1} 段的候選軌道符合' in text, text)
    for name in ('own', 'phone'):
        data.write_tracks(tmp / f'unfit {name}.bin', [bent], [own if name == 'own' else others[0]], {})
    nothing = compare_tracks(tmp / 'unfit phone.bin', tmp / 'unfit own.bin', tolerance)
    text, verdict = page.against_laptop(nothing), run_phone_test.same_objects(nothing)
    check('phone: no orbit to judge by is not called the same', nothing['judged'] == 0 and '符合筆電' not in text and '無法判斷' in text and not verdict['ok'] and '無法判斷' in verdict['problem'], f'{text} {verdict}')
    for name in ('own', 'phone'):
        data.write_tracks(tmp / f'unfit {name}.bin', [bent, *tracklets[1:]], [none if name == 'own' else own, *candidates[1:]], {})
    more = compare_tracks(tmp / 'unfit phone.bin', tmp / 'unfit own.bin', tolerance)
    check('phone: orbits that only the phone has are recorded and shown', more['problem'] is None and more['unfit']['only_phone'] == 1 and '1 段只有手機有候選軌道' in page.against_laptop(more), str(more))
    off = [dataclasses.replace(c, states=c.states + [1e3, 1e3, 1e3, 0, 0, 0]) for c in candidates[1:]]
    check('phone: a wrong orbit where one does fit is refused', compare(bent, own, off)['problem'])


def protocol_2(check, job, payload, tmp):
    """The first version of the app gets spots and knows only protocol 2. Old laptop with new phone and new laptop with old phone must both work."""
    old = {k: v for k, v in job.items() if k != 'images'}
    child = Child(SIMULATED_PHONE)
    link = phone.SocketLink('127.0.0.1', int(next(child.lines).split()[1]))
    link.open(time.monotonic() + 10)
    link.send(dict(old, type='job', protocol='bastion.phone-link/2'), payload)
    kind, end = None, time.monotonic() + 60
    while kind not in ('tracks', 'error'):
        message, content = link.receive(end)
        kind = message['type']
    link.close()
    child.stop()
    (tmp / 'protocol-2.bin').write_bytes(content)
    mark = dict(run_id=job['run_id'], input_sha256=hashlib.sha256(payload).hexdigest())
    check('protocol 2: the phone serves a laptop that knows only it', kind == 'tracks' and data.read_tracks(tmp / 'protocol-2.bin')[2]['job'] == mark, str(message))

    sent = []

    class OldPhone:
        open = close = lambda self, *_: None
        send = lambda self, message, payload=b'': sent.append(message)
        receive = lambda self, end: (dict(type='tracks'), b'answer')
    phone.fetch(OldPhone(), job, payload, 5.0, lambda **_: None)
    check('protocol 2: the laptop sends spots with it, without new fields', sent[0]['protocol'] == 'bastion.phone-link/2' and set(sent[0]) == set(old) | {'type', 'protocol'}, str(sent[0].keys()))
    check('  and accepts the mark of an old phone', phone.job_mark(job, payload) == mark)


def junk_ends(check):
    """The sending of a junk line by run_phone_test.py: a connect that hangs once, a phone that says nothing, the name of the line."""
    def outcome(fn, *args):
        try:
            return fn(*args)
        except Exception as error:
            return repr(error)

    def closer(server):
        try:
            with server.accept()[0] as line:
                while line.recv(1 << 16):
                    pass
        except OSError:
            pass                    # the test is over before anyone came

    real, once = socket.create_connection, []

    def hangs_once(*args, **kwargs):
        if not once:
            once.append(True)
            raise TimeoutError('timed out')
        return real(*args, **kwargs)
    with socket.create_server(('127.0.0.1', 0)) as server:
        threading.Thread(target=closer, args=(server,), daemon=True).start()
        socket.create_connection = hangs_once
        try:
            got = outcome(run_phone_test.ends, SimpleNamespace(address=server.getsockname()), b'junk\n')
        finally:
            socket.create_connection = real
    check('phone junk: a connect that hangs once is tried again', got is True and bool(once), str(got))

    with socket.create_server(('127.0.0.1', 0)) as server:      # nobody accepts: the line is open and stays silent
        got = outcome(run_phone_test.ends, SimpleNamespace(address=server.getsockname()), b'junk\n')
    check('phone junk: a phone that holds the line in silence has not ended it', got is False, str(got))

    def fails(*args):
        raise TimeoutError('timed out')
    real, run_phone_test.ends = run_phone_test.ends, fails
    try:
        got = outcome(run_phone_test.test_junk, SimpleNamespace(images=None), None)
    finally:
        run_phone_test.ends = real
    check('phone junk: a failed send names the line', isinstance(got, dict) and not got['ok'] and 'nested' in got['problem'], str(got))


def lost(fn, *args):
    """The reason of PhoneLost, or None."""
    try:
        fn(*args)
    except phone.PhoneLost as error:
        return str(error)
    return None


def main():
    checks = []

    def check(name, ok, detail=''):
        checks.append(bool(ok))
        print(f'{"PASS" if ok else "FAIL"}: {name}' + (f'\n{detail}' if detail and not ok else ''), flush=True)

    with tempfile.TemporaryDirectory(prefix='verify_stage_', ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp) / '發表會 測試'
        world = stage_world(tmp / '世界 一')
        blind = stage_world(tmp / '世界 二', like=tmp / '世界 一')
        shown = world.busiest()
        job, payload, observers = world.phone_input([shown])
        job['run_id'] = 'test'

        # --- truth stays out ---
        with np.load(tmp / '世界 一' / 'measurements' / 'ideal' / 'l1-0000.npz') as z:
            assert 'measurement_id' in z.files
        with np.load(io.BytesIO(payload)) as z:
            check('the phone gets exactly time, observer, direction, error, observer states and satellite numbers', set(z.files) == {'t', 'observer', 'u', 'sigma', 'step', 'states', 'satellite'}
                  and z['states'].shape[1] == 1 and set(z['observer'].tolist()) == {shown})
        leaks = [(p.name, w) for p in (ROOT / 'stage').glob('*.py') for w in words_in_code(p) if any(h in w.lower() for h in HIDDEN)]
        check('only the arguments of the scoring name the truth', sorted(set(leaks)) == [
            ('control.py', 'scoring.json'), ('page.py', 'scoring.json'), ('world.py', '--truth')], str(sorted(leaks)))

        protocol_2(check, job, payload, tmp)

        # --- three complete runs at the same time ---
        config = json.loads(score_od.DEFAULT_CONFIG.read_text(encoding='utf-8'))
        config['limits']['pos_err_m'] = 101
        (tmp / 'limits.json').write_text(json.dumps(config), encoding='utf-8')

        progress = {}

        def run(name, where, kind=Run, **kw):
            told = progress.setdefault(name, [])
            return kind(where, tmp / 'runs' / name, [shown], workers=1, **dict(dict(config=tmp / 'limits.json', tell=lambda _: None, progress=lambda stage, done, total, note='': told.append(done / total)), **kw))
        runs = [run('normal', world, simulated=['--fault', 'none']), run('unplugged', world, simulated=['--fault', 'disconnect']), run('blind', blind)]
        ports = {}

        def ask(fault):
            child = Child(SIMULATED_PHONE, '--fault', fault, '--delay', 40)
            link, path = phone.SocketLink('127.0.0.1', int(next(child.lines).split()[1])), tmp / f'{fault}.bin'
            heard = [time.monotonic()]      # last sign of life: the phone's own computing time is not the laptop's delay

            def exchange():
                path.write_bytes(phone.fetch(link, job, payload, 4.0 if fault == 'slow' else 120.0, lambda **_: heard.append(time.monotonic())))
                phone.check_tracks(path, job, payload, observers, 0.01)
            reason = lost(exchange)
            seconds = time.monotonic() - heard[-1]
            link.close()
            child.stop()
            return reason, seconds
        faults = dict(slow='超過時限', silent='沒有回應', corrupt='損壞', **{'wrong-world': '別的世界'})
        with ThreadPoolExecutor(5) as pool:
            following, asked = [pool.submit(follow, r, ports) for r in runs], [pool.submit(ask, f) for f in faults]
            normal, unplugged, unseen = (x.result() for x in following)
            answers = [x.result() for x in asked]
        for (fault, words), (reason, seconds) in zip(faults.items(), answers):
            check(f'phone: {fault} is refused with its reason within 10 s of its last sign of life', reason and words in reason and seconds < 10, f'{reason} {seconds}')
        begin = time.monotonic()
        nobody = phone.SocketLink('127.0.0.1', 1)
        check('phone: nothing at the address', '連不上' in (lost(phone.fetch, nobody, job, payload, 1.0, print) or '') and time.monotonic() - begin < 10)
        log = lambda name: (tmp / 'runs' / name / 'log.txt').read_text(encoding='utf-8')
        final, backup = normal[-1], unplugged[-1]
        check('normal run ends with a result and the phone share', final['result'] and not final['backup'] and final['percent'] == 100 and
              '相同' in final['texts']['source'], str(final) + log('normal'))
        sent = data.read_tracks(tmp / 'runs' / 'normal' / 'phone' / 'tracks.bin')[1]
        check('  with the number of candidate orbits the phone sent', f'{sum(len(c.chi2) for c in sent)} 條候選軌道' in final['texts']['phoneState'], final['texts']['phoneState'])
        check('  with device and progress of the phone', any(s['texts']['phoneTitle'] == DEVICE and '計算中' in s['texts']['phoneState'] for s in normal))
        for name, share in (('normal', 'phone'), ('unplugged', 'standby')):
            made_from = {x['sha256'] for x in data.read_catalogue(tmp / 'runs' / name / 'result' / 'catalogue.json')['provenance']['inputs']}
            check(f'{name}: the catalogue was made from the file of the {share}', made_from == {
                sha256_file(tmp / 'runs' / name / part / 'tracks.bin') for part in ('laptop', share)})
        check('the scoring used the limits it was given', json.loads((tmp / 'runs' / 'normal' / 'result' / 'score.json').read_text(encoding='utf-8'))['limits']
              == config['limits'] and final['result']['rows'][0][1] == '101 公尺')
        check('unplugged run ends with a result and says so', backup['result'] and backup['backup'] and backup['percent'] == 100 and
              backup['texts']['phoneTitle'] == '筆電備援' and '筆電備援' in backup['texts']['source'], str(backup) + log('unplugged'))
        check('  it said so before the laptop had finished', any(s['backup'] and s['percent'] < STEPS['laptop'][1] for s in unplugged))
        orbits = {name: data.read_catalogue(tmp / 'runs' / name / 'result' / 'catalogue.json')['orbits'] for name in ('normal', 'unplugged', 'blind')}
        check('  with the same catalogue', orbits['normal'] == orbits['unplugged'])
        check('a world without truth gives the same catalogue', orbits['normal'] == orbits['blind'], log('blind'))
        check('  then the scoring fails: an error, no numbers', unseen[-1]['error'] and unseen[-1]['result'] is None and 'big' not in unseen[-1]['texts'], str(unseen[-1]))
        for name, seen in (('normal', normal), ('unplugged', unplugged)):
            percent = [s['percent'] for s in seen]
            check(f'{name}: progress only rises', percent == sorted(percent) and len(set(percent)) > 4, str(percent))
            told = progress[name]
            check(f'{name}: the console gets the same progress', told == sorted(told) and len(set(told)) > 4 and told[-1] == 1, str(told))
            ends = [x for x in (read_progress(line.split('] ', 1)[-1]) for line in log(name).splitlines()) if x]
            check(f'{name}: the log keeps only the end of each stage', '##progress' not in log(name) and ends == [(100, True)] * 3, log(name))
            check(f'{name}: no result before the scoring has ended', all(
                (s['result'] is None and 'big' not in s['texts'] and not re.search(r'\d', s['texts']['objectCount'])) == (s['percent'] < 100) for s in seen))

        # --- what the phone may send ---
        prepared = copy.copy(world)     # reading the input once is enough
        prepared.phone_input = lambda _: (dict(job), payload, observers)
        standby = data.read_tracks(tmp / 'runs' / 'normal' / 'standby' / 'tracks.bin')[:2]

        def replay(name, change=lambda t, c, m: (t, c, m), device='X', first=(), broken=(), kind=Replay, **kw):
            def answer(send, job, payload):
                for message in ({'type': 'hello', 'device': device}, *first):
                    send(message)
                t, c, m = change(*standby, dict(provenance=job['provenance'], job=phone.job_mark(job, payload)))
                data.write_tracks(tmp / f'{name}.bin', t, c, m)
                content = (tmp / f'{name}.bin').read_bytes()
                send(dict(type='tracks', bytes=len(content)), content)
            r = run(name, prepared, kind, address=handset(answer), **kw)
            r.earlier, r.broken = tmp / 'runs' / 'normal', broken
            r.start()
            r.finished.wait(20)
            try:
                s = page.page_state(r)
                json.dumps(s, ensure_ascii=False).encode()
            except Exception as error:
                return r, dict(error=f'no page: {error!r}', result=None, backup=None, texts={})
            return r, s

        # --- a console that does not take any output, as Windows does while text is selected ---
        gate, stuck, printed = threading.Event(), threading.Event(), []

        def blocked(*text):
            stuck.set()
            gate.wait(60)
            printed.append(text)

        def deliver(send, job, payload):
            send(dict(type='hello', device='X'))
            for k in range(3):
                send(dict(type='progress', done=k, total=3))
            data.write_tracks(tmp / 'console.bin', *standby, dict(provenance=job['provenance'], job=phone.job_mark(job, payload)))
            content = (tmp / 'console.bin').read_bytes()
            send(dict(type='tracks', bytes=len(content)), content)
        r = run('console', prepared, Chatty, address=handset(deliver), tell=blocked, progress=blocked)
        r.earlier, states = tmp / 'runs' / 'normal', []

        def look():         # in a thread of its own: it would never come back from a state that waits for the console
            while not (states and (states[-1]['score_ready'] or states[-1]['error'])):
                states.append(r.state())
                time.sleep(0.01)
        r.start()
        looking = threading.Thread(target=look, daemon=True)
        looking.start()
        looking.join(10)
        ended = r.finished.wait(5)
        writers = sum(x.name == 'stage console' for x in threading.enumerate())
        check('blocked console: page, phone and calculation go on to the result', stuck.is_set() and not printed and not looking.is_alive() and ended and
              states[-1]['score_ready'] and states[-1]['phone']['status'] == 'done' and states[-1]['lost'] is None, str(states[-1:]))
        waiting = len(r.console.items) if hasattr(r, 'console') else None
        check('  one thread waits for it, and only the newest progress', writers == 1 and waiting is not None and waiting <= 5, f'{writers} threads, {waiting} lines')
        gate.set()
        deadline = time.monotonic() + 10
        while not (printed and str(printed[-1][0]).startswith('完成')) and time.monotonic() < deadline:
            time.sleep(0.02)
        check('  afterwards every message is shown, in order', len(printed) <= 6 and [x[0][:2] for x in printed if len(x) == 1] == ['手機', '完成'] and
              printed[-2][1:3] == (100, 100), str(printed))

        def each(x, **change):
            return [dataclasses.replace(y, **{k: f(y) for k, f in change.items()}) for y in x]

        def turned(angle):
            c, s = np.cos(angle), np.sin(angle)
            matrix = np.array([[c, s, 0], [-s, c, 0], [0, 0, 1]])
            return lambda x: x.u @ matrix / np.linalg.norm(x.u @ matrix, axis=1, keepdims=True)

        def recomputed(t, c, m):        # as another processor: last digits of the directions differ, M3 starts from them
            t = each(t, u=turned(1e-15))
            return t, m3.find_candidates(t, workers=1), m
        r, s = replay('same')
        check('phone: a file equal to the laptop copy is used', r.joined == ['laptop', 'phone'] and s['result'] and not s['backup'], str(s))
        r, s = replay('other-processor', recomputed)
        check('phone: differences in the last digits are accepted', r.joined == ['laptop', 'phone'] and s['result'] and not s['backup'], str(s))
        spoil = {
            'nothing found': lambda t, c, m: ([], [], m),
            'one tracklet missing': lambda t, c, m: (t[1:], c[1:], m),
            'directions 1 arcmin off': lambda t, c, m: (each(t, u=turned(np.radians(1 / 60))), c, m),
            'times 1 ms off': lambda t, c, m: (each(t, t=lambda x: np.r_[x.t[0], x.t[1] + 1e-3, x.t[2:]]), c, m),
            'other sigma': lambda t, c, m: (each(t, sigma=lambda x: 2 * x.sigma), c, m),
            'other number of detections': lambda t, c, m: (each(t, n_detections=lambda x: x.n_detections + 1), c, m),
            'observer 5 m away': lambda t, c, m: (each(t, pos=lambda x: x.pos + 3.0), c, m),
            'observer velocity': lambda t, c, m: (each(t, vel=lambda x: x.vel + 1.0), c, m),
            'no candidates': lambda t, c, m: (t, each(c, states=lambda x: x.states[:0], covs=lambda x: x.covs[:0], chi2=lambda x: x.chi2[:0]), m),
            'candidate states zero': lambda t, c, m: (t, each(c, states=lambda x: 0 * x.states), m),
            'candidate states huge': lambda t, c, m: (t, each(c, states=lambda x: 1e200 * x.states), m),
            'candidate 1 km off': lambda t, c, m: (t, each(c, states=lambda x: x.states + [1e3, 1e3, 1e3, 0, 0, 0]), m),
            'candidate covariance zero': lambda t, c, m: (t, each(c, covs=lambda x: 0 * x.covs), m),
            'candidate covariance off the diagonal': lambda t, c, m: (t, each(c, covs=lambda x: x.covs + 1e30 * (1 - np.eye(6))), m),
            'candidate chi2': lambda t, c, m: (t, each(c, chi2=lambda x: x.chi2 + 1), m),
            'candidate time': lambda t, c, m: (t, each(c, t_ref=lambda x: standby[0][0].t[0]), m),
            'another run': lambda t, c, m: (t, c, dict(m, job=dict(m['job'], run_id='yesterday'))),
            'another input': lambda t, c, m: (t, c, dict(m, job=dict(m['job'], input_sha256='0' * 64))),
            'another seed': lambda t, c, m: (t, c, dict(m, provenance=dict(m['provenance'], seed=4))),
            'another observer': lambda t, c, m: (each(t, observer=lambda x: (shown + 1) % N_OBSERVERS), c, m),
            'no metadata': lambda t, c, m: (t, c, {})}
        for name, change in spoil.items():
            r, s = replay(name, change)
            check(f'phone: {name}: the backup is used and the page says why', r.joined == ['laptop', 'standby'] and s['result'] and s['backup'] and
                  s['texts']['phoneState'] in s['texts']['source'] and '筆電備援' in s['texts']['source'], str(s))
        r, s = replay('no comparison', broken=('standby',))
        check('backup fails, phone is good: finishes with the phone and says it was not compared', r.joined == ['laptop', 'phone'] and s['result'] and
              not s['backup'] and '無法比對' in s['texts']['source'], str(s))
        r, s = replay('join', kind=Choosy)
        check('the phone passes every check but M4 fails on it: the backup is used and the page says why', r.joined == ['laptop', 'standby'] and s['result'] and
              s['backup'] and '合併' in s['texts']['phoneState'], str(s))
        x, c = standby[0][0], standby[1][0]
        worse = lambda own, off: _candidates(x, dataclasses.replace(c, chi2=c.chi2 - c.chi2[0] + own + off), x, dataclasses.replace(c, chi2=c.chi2 - c.chi2[0] + own))['candidate_best_chi2']
        limit = load_tolerance(PHONE_CONFIG)['candidate_best_chi2']
        check('phone: a worse best candidate counts relative to how badly the orbit fits anyway', worse(0, 9) <= limit < worse(0, 11) and
              worse(1.9e6, 200) <= limit < worse(1.9e6, 1.9e6), f'{worse(0, 9)} {worse(0, 11)} {worse(1.9e6, 200)} {worse(1.9e6, 1.9e6)}')
        unfit_orbits(check, standby, load_tolerance(PHONE_CONFIG), tmp)
        r, s = replay('both lost', spoil['no metadata'], broken=('standby',))
        check('backup and phone fail: an error, no numbers', r.joined is None and s['result'] is None and s['error'], str(s))
        check('  and the page does not go on waiting for them', '沒有成績' in s['texts'].get('waitingTitle', '') and '計算中' not in s['texts']['groupCount'] + s['texts']['objectCount'] and
              '還沒算完' in normal[0]['texts'].get('waitingTitle', ''), str(s))

        # --- this run against a rehearsal ---
        r, s = replay('like the rehearsal', rehearsal=tmp / 'runs' / 'normal')
        check('rehearsal: the same scores are said to be the same, with their values', '成績相同' in s['texts']['rehearsal'] and s['texts']['found'] in s['texts']['rehearsal'] and
              s['result'].get('rehearsal_differs') is False, str(s))
        shutil.copytree(tmp / 'runs' / 'normal', tmp / 'runs' / 'worse')
        worse = tmp / 'runs' / 'worse' / 'result' / 'score.json'
        kept = json.loads(worse.read_text(encoding='utf-8'))
        worse.write_text(json.dumps(dict(kept, found=1, orbit_pass=0.5, parameter_pass=dict(kept['parameter_pass'], pos_err_m=0.5))), encoding='utf-8')
        r, s = replay('unlike the rehearsal', rehearsal=tmp / 'runs' / 'worse')
        check('  different ones are shown side by side and marked', all(x in s['texts']['rehearsal'] for x in ('成績不同', '50.0%', '100.0%', '位置合格率')) and '速度合格率' not in s['texts']['rehearsal'] and
              s['result'].get('rehearsal_differs') is True, str(s))
        begun = {p.name for p in (tmp / 'runs').iterdir()}
        base = ('--world', tmp / '世界 一', '--port', 0, '--phone', 'none', '--output-root', tmp / 'runs', '--exit-when-done', '--config', tmp / 'limits.json', '--to-hour', HOURS)
        given = ('--noise-arcsec', NOISE_ARCSEC, '--seed', 3, '--rehearsal')
        for name, words, options in (('a missing folder', '沒有完成', (*base, *given, tmp / 'runs' / 'nothing')), ('a run without a score', '沒有完成', (*base, *given, tmp / 'runs' / 'blind')),
                                     ('other angle errors', '輸入', (*base, '--noise-arcsec', NOISE_ARCSEC, '--seed', 4, '--rehearsal', tmp / 'runs' / 'normal')),
                                     ('another world', '輸入', (*base, *given, tmp / 'runs' / 'normal', '--world', tmp / '世界 二')),
                                     ('other limits', '門檻', (*base, *given, tmp / 'runs' / 'normal', '--config', score_od.DEFAULT_CONFIG))):
            code, out = call(run_stage.main, *options)
            errors = [x for x in out.splitlines() if x.startswith('錯誤')]
            check(f'rehearsal: {name} is refused before anything starts', code == 1 and len(errors) == 1 and '彩排' in errors[0] and words in errors[0] and
                  {p.name for p in (tmp / 'runs').iterdir()} == begun, out[-600:])
            for p in (tmp / 'runs').iterdir():
                if p.name not in begun:
                    shutil.rmtree(p)
        check('  one of the same input is accepted', not raises(ValueError, rehearsal.check, tmp / 'runs' / 'normal', world, config['limits']))
        strict = json.loads((ROOT / 'contracts' / 'stage-default.json').read_text(encoding='utf-8')) if (ROOT / 'contracts' / 'stage-default.json').exists() else {}
        strict.setdefault('phone_tolerance', {})['direction_arcsec'] = 100
        (tmp / 'loose.json').write_text(json.dumps(strict), encoding='utf-8')
        try:
            r, s = replay('tolerance', lambda t, c, m: (each(t, u=turned(1e-6)), c, m), phone_config=tmp / 'loose.json')
            ok = not s['backup'] and s['result'] and replay('tight', lambda t, c, m: (each(t, u=turned(1e-6)), c, m))[1]['backup']
        except TypeError as error:
            ok, s = False, error
        check('phone: the tolerance comes from one file', ok, str(s))
        r, s = replay('bad text', device='\ud800\n\x07' + 'x' * 500)
        check('phone: an unprintable, endless name does no harm', s['result'] and len(s['texts']['source']) < 400 and
              all(ch.isprintable() for ch in json.loads((r.folder / 'stage.json').read_text(encoding='utf-8'))['device']), str(s))
        for name, message in {'error text': dict(type='error', message='\ud800\x07' + 'y' * 5000), 'deep json': b'[' * 200000, 'a list': b'[]'}.items():
            r, s = replay(name, first=[message])
            reason = s['texts'].get('phoneState', '')
            check(f'phone: {name}: backup with a short clean reason', s['result'] and s['backup'] and len(reason) < 120 and reason.isprintable() and
                  '程式錯誤' not in reason, str(s))
        r, s = replay('counts', first=[dict(type='progress', done=-5, total=3), dict(type='progress', done=1, total=10**30), dict(type='error', message='x')])
        check('phone: impossible progress is ignored', r.state()['phone']['done'] >= 0 and (r.state()['phone']['total'] or 0) < 10**7, str(r.state()))

        # --- the test script for the real phone ---
        code, out, record = phone_test(tmp / '世界 一', tmp)
        tests = record['tests']
        check('phone test: same objects, no break, cable noticed and usable again', code == 0 and all(tests[k]['ok'] for k in ('same', 'junk', 'long', 'cable')) and
              tests['same']['tracklets'] > 0 and tests['cable']['works_again'] and tests['cable']['noticed_s'] < 10, out + str(record))

        junk_ends(check)

        # --- the page ---
        html = page.PAGE.read_text(encoding='utf-8')
        parsed = Page(html)
        missing = set(final['texts']) - set(parsed.text)
        check('the page has a place for every text', not missing, str(missing))
        check('  and holds no value of its own there', not [k for k in final['texts'] if parsed.text[k].strip()])
        check('no network address in the page', not re.search(r'(https?:)?//[a-z]', html, re.I))
        folder = tmp / 'runs' / 'normal'
        now = page.page_state(runs[0])
        score = json.loads((folder / 'result' / 'score.json').read_text(encoding='utf-8'))
        check('texts are the numbers of score.json', now['texts']['big'] == '100.0%' and now['texts']['found'] == f'找到 {score["found"]} / {score["eligible"]} 個' and
              len(now['result']['rows']) == len(score['limits']) and page.number(score['error_median']['pos_err_m']) in now['texts']['median'], str(now['texts']))
        kept, wording = tmp / 'runs' / 'same', {}
        for status in ('provisional: x', None, 'something else', 'final: decided by the user'):
            text = json.loads((kept / 'result' / 'score.json').read_text(encoding='utf-8'))
            (kept / 'result' / 'score.json').write_text(json.dumps(dict(text, limits_status=status)), encoding='utf-8')
            wording[status] = page.result(kept)['texts']['limitsNote']
        check('limits are provisional unless the file says final', [('暫定' in x, '已定案' in x) for x in wording.values()] == [(True, False)] * 3 + [(False, True)], str(wording))
        entries = json.loads((kept / 'result' / 'catalogue.json').read_text(encoding='utf-8'))
        pair = next(o for o in entries['orbits'] if len(o['tracklets']) == 2)
        entries['orbits'].append(dict(pair, tracklets=[pair['tracklets'].pop()]))
        (kept / 'result' / 'catalogue.json').write_text(json.dumps(entries), encoding='utf-8')
        single = run('single', world)
        single.folder = kept
        single._set(catalogue_ready=True)
        check('an orbit counts as joined from two tracklets on', page.page_state(single)['texts']['groupCount'] == '2')
        words = re.sub(r'<[^>]*>', '', html)
        check('the page says that the boxes are not detections', '框線取自模擬的正確位置，不是演算法偵測結果' in now['texts']['boxNote'])
        check('  and what else its numbers cover', '兩段以上' in words and '只算找到的' in now['texts']['median'] and '合格目標' in now['texts']['misses'])
        check('the page names the input as not an image', '理想量測' in now['texts']['input'] and '不是影像' in now['texts']['input'])
        check('globe orbits come from the catalogue', np.shape(page.globe_orbits(runs[0])) == (2, len(world.globe_times()), 3))
        spots = world.view(shown, [shown])['spots']
        check('camera view: one spot per tracklet', len(spots) == len(standby[0]) and all(len(p) == 6 for s in spots for p in s), str(len(spots)))

        # Spoil one orbit by 1 km: first the page refuses the old score, after scoring again its numbers differ.
        path = folder / 'result' / 'catalogue.json'
        spoiled = json.loads(path.read_text(encoding='utf-8'))
        next(o for o in spoiled['orbits'] if len(o['tracklets']) == 3)['state'][0] += 1000.0
        path.write_text(json.dumps(spoiled), encoding='utf-8')
        s = page.page_state(runs[0])
        check('changed catalogue, old score: no numbers', s['result'] is None and 'big' not in s['texts'] and 'catalogue.json' in s['error'], str(s))
        code, out = call(score_od.main, '--run', folder / 'result', *world.score_arguments(), '--config', folder / 'scoring.json')
        s = page.page_state(runs[0])
        check('scored again: the page shows the worse result', code == 0 and s['texts']['big'] == '50.0%' and s['texts']['median'] != now['texts']['median'] and
              s['result']['verdicts']['orbitGoal'] is False and s['result']['rows'][0][2] == '50.0%', out + str(s['texts']))
        x = compare_runs(folder / 'result', tmp / 'runs' / 'unplugged' / 'result')
        check('comparison with a rehearsal sees the changed orbit', x['only_here'] == x['only_there'] == 0 and abs(x['position_m'] - 1000) < 1, str(x))
        check('  and equal runs as equal', compare_runs(tmp / 'runs' / 'blind' / 'result', tmp / 'runs' / 'unplugged' / 'result') == dict(
            orbits=len(IDS), only_here=0, only_there=0, position_m=0.0))
        check('rounding never reaches a target', (page.percent(0.8499), page.percent(0.85), page.percent(0.99999), page.percent(None)) == ('84.9%', '85.0%', '99.9%', '無'))
        check('small and large numbers', [page.number(v) for v in (2.62e-7, 0.0001, 0.0035, 3.578, 1000.0, 0.0)] == ['2.6×10⁻⁷', '0.0001', '0.0035', '3.58', '1000', '0'])

        # --- stopping ---
        (tmp / 'sleeper.py').write_text(SLEEPER, encoding='utf-8')
        children = [Child(tmp / 'sleeper.py', tmp / f'{k}.txt') for k in 'ab']
        for child in children:
            next(child.lines)
        size = lambda k: (tmp / f'{k}.txt').stat().st_size if (tmp / f'{k}.txt').exists() else 0
        deadline = time.monotonic() + 10
        while not (size('a') and size('b')) and time.monotonic() < deadline:
            time.sleep(0.05)
        children[0].stop()
        before = size('a'), size('b')
        time.sleep(0.6)
        after = size('a'), size('b')
        check('stop ends a child with its descendants and nothing else', 0 < before[0] == after[0] and after[1] > before[1], f'{before} {after}')
        children[1].stop()
        halted = run('halted', world, simulated=['--fault', 'none'])
        server = page.serve(halted, {}, 0)
        halted.start()
        while not halted.children:
            time.sleep(0.02)
        halted.stop()
        s = page.page_state(halted)
        check('a stopped run leaves no process and shows no result', halted.finished.is_set() and s['result'] is None and '停止' in s['error'] and
              all(c.process.poll() is not None for c in halted.children), str(s))
        check('a port in use is refused', raises(OSError, page.serve, halted, {}, server.server_address[1]))
        server.server_close()
        (tmp / 'file').write_text('', encoding='utf-8')
        try:
            code, out = call(run_stage.main, '--world', tmp / '世界 一', '--port', 0, '--phone', 'none', '--to-hour', 1, '--output-root', tmp / 'file', '--exit-when-done')
        except OSError as error:
            code, out = None, repr(error)
        errors = [x for x in out.splitlines() if x.startswith('錯誤')]
        check('an unwritable output folder gives one clear line', code == 1 and len(errors) == 1 and '寫' in errors[0], out)
        (tmp / 'empty').mkdir()
        check('a folder that is no world is refused', raises(FileNotFoundError, IdealWorld, tmp / 'empty', 10, 1, 0, 1))

    print(f'{sum(checks)}/{len(checks)} passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
