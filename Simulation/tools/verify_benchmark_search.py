"""T26 acceptance: the narrowed benchmark and the hardware records (pure tier: made-up throughput curves and hardware).

Nothing is measured here: no replay, no Unreal, no disk writes. Real measurements against --full-scan and the 5-minute
target are checks matches_full_scan and wall_time of `verify_benchmark.py --full` on the lab PC.

  exact_curves     best point at 1/4 to 4 times the guess, 1 to 256 logical cores: same workers as the full scan
  special_curves   flat, single core, more than 60 cores, best at either end, both measured computers
  noisy_curves     +-2 % noise: always the same workers; +-5 %: no worse than two full scans agree with each other
  cost             a clear curve takes at most 4 replays; repeats only where they can change the choice
  gpu_disk         one GPU run and one disk write; three only within 10 % of a rule threshold; same recommendation
  reuse            unchanged hardware: nothing is measured; benchmark.json and the run config stay usable
  changes          every hardware field, the runtime, the rules, the settings or another computer: measured again
  bad_records      damaged, incomplete, edited or foreign records are never a result
  failures         a failed benchmark exits with an error, writes no result and leaves no record to reuse
  lab_checks       the --full checks of verify_benchmark.py accept a good pair and refuse a wrong or slow one (stand-in data)
  second_run       (Windows) the real command with this computer's real hardware data ends within 5 s
"""
import argparse
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import tempfile
import time
import types
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if importlib.util.find_spec('jplephem') is None:  # not in CI; only imported on the way to run_autonomous_worlds, never used here
    sys.modules['jplephem'] = sys.modules['jplephem.spk'] = mock.MagicMock()
from tools import benchmark_hardware as bench  # noqa: E402
from tools.run_autonomous_worlds import resolve_benchmark_parallel_worlds  # noqa: E402
from tools.run_config import load_run_config  # noqa: E402

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')

CORES = (1, 2, 3, 4, 6, 8, 12, 16, 20, 24, 28, 32, 48, 60, 64, 96, 128, 256)
# Replays measured for T02 and T09: the laptop (one sample each) and the lab computer (three samples each).
LAPTOP = {1: [17.8], 2: [26.5], 4: [27.9], 8: [31.2], 16: [33.4]}
LAB = {1: [12.88, 11.46, 9.69], 2: [16.04, 16.08, 15.74], 4: [24.30, 24.19, 23.69], 8: [32.98, 33.27, 31.98],
       16: [34.85, 34.36, 34.71], 28: [33.57, 33.20, 41.16]}
MACHINE = dict(cpu='Test CPU', physical_cores=8, logical_cores=16, gpu='Test GPU', vram_mb=8192.0, ram_total_mb=32600.0,
               disk_model='Test SSD', disk_total_gb=1000.2)


def grid(cores):
    """The points of the full scan, written out again here."""
    top = min(cores, 60)
    return sorted({w for w in (1, 2, 4, 8, 16, 32) if w <= top} | {top})


def full_answer(sample, cores):
    """The full scan's rule, written out again here: median of 3, fewest workers with at least 85 % of the best."""
    rates = {w: statistics.median(sample(w, k) for k in range(3)) for w in grid(cores)}
    return min(w for w in rates if rates[w] >= .85 * max(rates.values()))


def narrowed(sample, cores, guess=None):
    """The tool's answer and the number of replays it took."""
    taken = {}

    def measure(workers):
        out = []
        for w in workers:
            k = taken.get(w, 0); taken[w] = k + 1; out.append(sample(w, k))
        return out
    guess = guess or bench.guess_workers(dict(MACHINE, logical_cores=cores), [])
    rates = bench.search_workers(measure, cores, guess, 3)
    assert set(rates) <= set(grid(cores)) and max(taken.values()) <= 3, (cores, taken)
    return bench.summarise_cpu(rates)['knee_workers'], sum(taken.values())


def curve(peak, rise, fall):
    return lambda w, k=0: 100 * ((w / peak) ** rise if w <= peak else (peak / w) ** fall)


def noisy(clean, amount, seed):
    return lambda w, k: clean(w) * (1 + random.Random(f'{seed}/{w}/{k}').uniform(-amount, amount))


def curves():
    for cores in CORES:
        guess = min(60, max(1, cores // 2))
        for factor in (.25, .35, .5, .71, 1, 1.41, 2, 2.83, 4):
            for rise in (.15, .3, .5, .8, 1.2):
                for fall in (0, .1, .3, 1):
                    yield cores, guess, curve(max(1, guess * factor), rise, fall)


def check_exact_curves():
    n = 0
    for cores, _, clean in curves():
        # Other guesses too: a record of another computer may point anywhere.
        for guess in {None, *grid(cores)}:
            got, _ = narrowed(clean, cores, guess); want = full_answer(clean, cores)
            assert got == want, f'{cores} cores, guess {guess}: {got}, full scan {want}, {[clean(w) for w in grid(cores)]}'
            n += 1
    return f'{n} curve and guess pairs, different answers = 0 (limit 0)'


def check_special_curves():
    cases = {'flat, 16 cores': (lambda w, k: 50., 16), 'flat, 128 cores': (lambda w, k: 50., 128), 'one core': (lambda w, k: 5., 1),
             'always rising, 128 cores': (lambda w, k: float(w), 128), 'always rising, 64 cores': (lambda w, k: float(w), 64),
             'always falling, 128 cores': (lambda w, k: 100. / w, 128), 'laptop': (lambda w, k: LAPTOP[w][0], 16),
             'lab computer': (lambda w, k: LAB[w][k], 28)}
    found = {}
    for name, (sample, cores) in cases.items():
        got, replays = narrowed(sample, cores); want = full_answer(sample, cores)
        assert got == want and got <= 60, f'{name}: {got}, full scan {want}'
        found[name] = f'{got} ({replays} replays)'
    assert bench.guess_workers(dict(MACHINE, logical_cores=1), []) == 1 and bench.guess_workers(dict(MACHINE, logical_cores=256), []) == 60
    return ', '.join(f'{k}: {v}' for k, v in found.items())


def check_noisy_curves():
    all_curves = list(curves()); counts = {}
    for amount in (.02, .05):
        wrong = itself = 0
        for i, (cores, _, clean) in enumerate(all_curves):
            sample = noisy(clean, amount, i); want = full_answer(sample, cores)
            wrong += narrowed(sample, cores)[0] != want
            itself += full_answer(noisy(clean, amount, f'again {i}'), cores) != want
        counts[amount] = (wrong, itself)
    n = len(all_curves)
    assert counts[.02][0] == 0, f'{counts[.02][0]} of {n} differ at 2 % noise'
    assert counts[.05][0] <= counts[.05][1], f'5 % noise: {counts[.05][0]} differ, two full scans differ in {counts[.05][1]}'
    return f'{n} curves; 2 %: {counts[.02][0]} differ (limit 0); 5 %: {counts[.05][0]} differ, two full scans of the same computer differ in {counts[.05][1]}'


def check_cost():
    lab = narrowed(lambda w, k: LAB[w][k], 28)[1]
    full = 3 * len(grid(28))
    assert lab <= 4, f'{lab} replays on the lab curve'
    # 4 workers reach 86 % of the best: a choice this close is repeated, the points that cannot change it are not.
    close = {1: 40., 2: 60., 4: 86., 8: 100., 16: 70.}; taken = {}

    def measure(workers):
        for w in workers:
            taken[w] = taken.get(w, 0) + 1
        return [close[w] for w in workers]
    bench.search_workers(measure, 16, 8, 3)
    assert taken[4] == taken[8] == 3 and taken[16] == 1 and taken.get(2) == 1 and 1 not in taken, taken
    return f'lab computer {lab} replays (limit 4; full scan {full}); close choice: replays per worker count {dict(sorted(taken.items()))}'


# ------------------------------------------------------------------------------------- whole program, fake measurements

class Fake:
    """Runs the benchmark program in this process with fake hardware and fake measurements, and counts the measurements."""
    def __init__(self, folder):
        self.folder, self.count, self.n = folder, dict(cpu=0, gpu=0, disk=0), 0
        self.machine, self.computer = dict(MACHINE), 'this computer'
        self.peak, self.gpu, self.disk, self.fail = 8, [(30., 40., 3000.)], [800.], None
        self.records = folder / 'records'; self.fixture = folder / 'fixture'; self.fixture.mkdir()
        (self.fixture / 'fixture.json').write_text('{"packets": 300}', encoding='utf-8')
        (folder / 'scenario.json').write_text('{}', encoding='utf-8')
        self.runtime = folder / 'runtime/Windows/BastionSim/Binaries/Win64/game.exe'; self.runtime.parent.mkdir(parents=True)
        self.runtime.write_bytes(b'runtime 1')
        paks = self.runtime.parents[2] / 'Content/Paks'; paks.mkdir(parents=True); (paks / 'game.utoc').write_bytes(b'table 1')

    def args(self, *extra):
        self.n += 1; self.out = self.folder / f'bench-{self.n}'
        return ['--output', str(self.out), '--fixture', str(self.fixture), '--scenario', str(self.folder / 'scenario.json'),
                '--runtime', str(self.runtime), '--records', str(self.records), *extra]

    def replay(self, fixture, output, workers):
        self.count['cpu'] += 1
        if self.fail == 'cpu': raise RuntimeError('injected replay failure')
        return dict(packets_per_s=curve(self.peak, .5, .3)(workers))

    def gpu_once(self, *_, **__):
        i = self.count['gpu']; self.count['gpu'] += 1
        if self.fail == 'gpu': raise RuntimeError('injected GPU failure')
        rate, util, peak = self.gpu[i % len(self.gpu)]
        return dict(scenario='s', seconds=60., captures=1800, captures_per_s=rate, gpu_util_mean_pct=util, vram_used_peak_mb=2000.), peak

    def disk_once(self, *_, **__):
        i = self.count['disk']; self.count['disk'] += 1
        if self.fail == 'disk': raise RuntimeError('injected disk failure')
        return self.disk[i % len(self.disk)]

    def run(self, *extra, args=None, real_hardware=False):
        """Returns benchmark.json; the measurements of this run are in self.count, the printed text in self.text."""
        self.count = dict(cpu=0, gpu=0, disk=0)
        consumer = types.ModuleType('tools.bench_consumer'); consumer.replay = self.replay
        patches = [mock.patch.dict(sys.modules, {'tools.bench_consumer': consumer}), mock.patch.object(bench, 'bench_gpu_ram_once', self.gpu_once),
                   mock.patch.object(bench, 'bench_disk_once', self.disk_once)]
        if not real_hardware:
            patches += [mock.patch.object(bench, 'machine_info', lambda folder: dict(self.machine)), mock.patch.object(bench, 'memory_mb', lambda: (32600., 20000.)),
                        mock.patch.object(bench, 'computer_id', lambda: self.computer)]
        said = io.StringIO()
        with contextlib.ExitStack() as stack:
            for p in patches: stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(said)); stack.enter_context(contextlib.redirect_stderr(said))
            try:
                bench.main(args or self.args(*extra))
            finally:
                self.text = said.getvalue()
        return json.loads((self.out / 'benchmark.json').read_text(encoding='utf-8'))

    @property
    def measured(self):
        return sum(self.count.values()) > 0

    def record(self):
        found = [p for p in self.records.glob('*.json') if '.previous-' not in p.name]
        assert len(found) == 1, found
        return found[0]


@contextlib.contextmanager
def fake():
    with tempfile.TemporaryDirectory(prefix='bastion-benchmark-') as folder:
        yield Fake(Path(folder).resolve())


def check_gpu_disk():
    seen = {}
    # name: (GPU samples, disk samples, expected GPU runs, expected disk writes)
    cases = {'clear': ([(30., 40., 3000.)], [800.], 1, 1),
             'GPU near 90/2 %': ([(30., 46., 3000.), (30., 44., 3000.), (30., 44.5, 3000.)], [800.], 3, 1),
             # The disk limit is a ratio of both measurements, so both are close to it.
             'disk near 2 worlds': ([(30., 40., 3000.)], [29., 31., 31.2], 3, 3)}
    for name, (gpu, disk, runs, writes) in cases.items():
        with fake() as f:
            f.machine['logical_cores'] = 60  # leaves the choice to the GPU and the disk
            f.gpu, f.disk = gpu, disk
            new = f.run(); count = dict(f.count); full = f.run('--full-scan')
            assert (count['gpu'], count['disk']) == (runs, writes), f'{name}: {count}'
            assert (f.count['cpu'], f.count['gpu'], f.count['disk']) == (3 * len(grid(60)), 3, 3), f'full scan: {f.count}'
            assert new['recommendations'] == full['recommendations'], f'{name}: {new["recommendations"]} {full["recommendations"]}'
            seen[name] = f'{runs} runs, {writes} writes'
    return '; '.join(f'{k}: {v}' for k, v in seen.items()) + '; all equal to the full scan'


def check_reuse():
    with fake() as f:
        first = f.run(); assert f.measured and not first.get('reused')
        started = time.monotonic(); second = f.run(); wall = time.monotonic() - started
        assert not f.measured and wall < 5, (f.count, wall)
        assert second['reused'] and second['recommendations'] == first['recommendations'] and second['schema'] == 'bastion.benchmark/1'
        cfg, _ = load_run_config(f.out / 'run-config-recommended.json')
        assert cfg['consumer']['workers'] == first['recommendations']['consumer_workers']
        worlds, _ = resolve_benchmark_parallel_worlds(f.out / 'benchmark.json')
        assert worlds == first['recommendations']['parallel_worlds']
        f.machine['ram_total_mb'] += 3.5  # Windows reports a few MB more or less after a firmware change
        f.run(); assert not f.measured, 'a few MB of RAM must not count as new hardware'
        for option in ('--force', '--full-scan'):
            again = f.run(option); assert f.measured and not again.get('reused'), option
        f.run(); assert not f.measured, 'a forced run replaces the record'
    return f'second run: 0 measurements, {wall:.2f} s (limit 5); --force and --full-scan measure again'


def check_changes():
    changes = {k: (v + 8192 if k == 'ram_total_mb' else v + 1 if isinstance(v, (int, float)) else v + ' 2') for k, v in MACHINE.items()}
    with fake() as f:
        f.run()
        assert set(MACHINE) == set(bench.HARDWARE_FIELDS), bench.HARDWARE_FIELDS
        for field, value in changes.items():
            f.machine = dict(MACHINE, **{field: value}); f.run(); assert f.measured, f'{field} changed and the old result was reused'
            f.run(); assert not f.measured, field
        f.machine = dict(MACHINE)
        f.run(); assert not f.measured, 'going back to the first hardware finds its own record'
        for name, change in {'runtime program': lambda: f.runtime.write_bytes(b'runtime 2'),
                             'runtime content': lambda: (f.runtime.parents[2] / 'Content/Paks/game.utoc').write_bytes(b'table 2')}.items():
            change(); f.run(); assert f.measured, name
            f.run(); assert not f.measured, name
        for name, patch in {'rules version': mock.patch.object(bench, 'RULES_VERSION', bench.RULES_VERSION + 1),
                            'rule text': mock.patch.object(bench, 'RULES', bench.RULES + ['one more'])}.items():
            with patch: f.run(); assert f.measured, name
        for extra in (['--repeats', '1'], ['--gpu-seconds', '20'], ['--disk-gb', '0.5']):
            f.run(*extra); assert f.measured, extra
        f.computer = 'same model, another computer'; f.run(); assert f.measured, 'another computer'
    return f'{len(changes)} hardware fields, 2 runtime files, 2 rule changes, 3 settings, another computer: all measured again'


def check_bad_records():
    def edit(path, change):
        data = json.loads(path.read_text(encoding='utf-8')); change(data); path.write_text(json.dumps(data), encoding='utf-8')

    def signed(change):  # an edit with a correct checksum, as an older or faulty program could write
        def do(path):
            def both(data): change(data); data['sha256'] = bench.record_checksum(data)
            edit(path, both)
        return do

    def faster(data): data['benchmark']['recommendations']['parallel_worlds'] = 9
    damage = {'empty': lambda p: p.write_bytes(b''), 'cut off': lambda p: p.write_bytes(p.read_bytes()[:200]), 'not text': lambda p: p.write_bytes(b'\xff\xfe\x00' * 50),
              'a list': lambda p: p.write_text('[]'), 'a number': lambda p: p.write_text('3'), 'edited': lambda p: edit(p, faster), 'edited, checksum right': signed(faster),
              'no checksum': lambda p: edit(p, lambda d: d.pop('sha256')), 'old format': signed(lambda d: d.update(schema='bastion.hardware-record/0')),
              'computer of another record': signed(lambda d: d['key'].update(computer='other'))}
    for section in ('schema', 'key', 'benchmark'):
        damage[f'no {section}'] = signed(lambda d, s=section: d.pop(s))
    for section in ('schema', 'machine', 'cpu', 'gpu', 'ram', 'disk', 'recommendations', 'parallel_world_limits', 'rules', 'measured_at'):
        damage[f'no benchmark {section}'] = signed(lambda d, s=section: d['benchmark'].pop(s))
    damage['no replay points'] = signed(lambda d: d['benchmark']['cpu'].update(points=[]))
    damage['no cores'] = signed(lambda d: [m.update(logical_cores=0) for m in (d['key']['hardware'], d['benchmark']['machine'])])
    damage['no disk speed'] = signed(lambda d: d['benchmark']['disk'].pop('mb_per_s'))
    for name, spoil in damage.items():
        with fake() as f:
            good = f.run()['recommendations']; spoil(f.record())
            again = f.run()
            assert f.measured and not again.get('reused') and again['recommendations'] == good, f'{name}: used as a result'
            f.run(); assert not f.measured, f'{name}: the new record is not used'
    with fake() as f:  # a file from another computer, also under this computer's file name: only a better guess
        f.computer = 'other'; f.peak = 2; f.run(); f.peak = 8; other = f.record(); content = other.read_bytes()
        f.computer = 'this computer'; f.run(); assert f.measured
        mine = next(p for p in f.records.glob('*.json') if p != other); mine.write_bytes(content)
        again = f.run(); assert f.measured and not again.get('reused'), 'another computer\'s record was used as a result'
        slow = dict(MACHINE, cpu='Slow', logical_cores=32); half = bench.guess_workers(slow, [])
        only_other = f.folder / 'only-other'; only_other.mkdir(); (only_other / 'copied.json').write_bytes(content)
        (only_other / 'broken.json').write_text('{')
        better = bench.guess_workers(slow, bench.load_records(only_other))
        assert (half, better) == (16, 4), (half, better)  # it chose 2 workers on 16 threads
    return f'{len(damage)} damaged records and 1 foreign record: 0 used as a result; foreign record moves the guess for 32 threads from {half} to {better}'


def check_failures():
    with fake() as f:
        f.run()
        for part in ('cpu', 'gpu', 'disk'):
            f.fail = part
            for extra in (['--force'], []):  # the second one must not turn the failure into the old success
                try:
                    f.run(*extra); raise AssertionError(f'{part} {extra}: a failure ended as success')
                except RuntimeError as error:
                    assert 'injected' in str(error)
                assert not (f.out / 'benchmark.json').exists() and not (f.out / 'run-config-recommended.json').exists(), part
            f.fail = None
            f.run(); assert f.measured
        f.runtime.unlink(); f.fail = 'gpu'
        try:
            f.run(); raise AssertionError('no runtime: the old result was used')
        except RuntimeError: pass
        blocked = f.folder / 'file'; blocked.write_text('x'); f.fail = None; f.records = blocked
        f.runtime.write_bytes(b'runtime 1')
        assert f.run()['recommendations'], 'a record that cannot be saved must not lose the measurement'
    return 'replay, GPU and disk failures, forced and then plain: 6 of 6 exit with the error and write no result'


def check_lab_checks():
    from tools import verify_benchmark as lab
    with fake() as f:
        def run(output, *_, full_scan=False, **__):
            args = f.args('--full-scan' if full_scan else '--force'); args[1] = str(output); f.out = output
            f.run(args=args); return 0
        given = argparse.Namespace(fixture=f.fixture, scenario=f.folder / 'scenario.json', gpu_seconds=60, disk_gb=2, runtime=f.runtime)
        with mock.patch.object(lab, '_run_benchmark', run):
            good, data, _ = lab.check_schema(f.folder / 'bench_1', given.fixture, given.scenario, 60, 2, given.runtime, f.folder)
            same = lab.check_matches_full_scan(data, f.folder / 'bench_full', given, f.folder)
            other = copy.deepcopy(data); other['recommendations']['consumer_workers'] += 1
            wrong = lab.check_matches_full_scan(other, f.folder / 'bench_full_2', given, f.folder)
        fast, slow = lab.check_wall_time([data, data]), lab.check_wall_time([data, dict(data, wall_s=301)])
    assert (good.passed, same.passed, wrong.passed, fast.passed, slow.passed) == (True, True, False, True, False), (same.detail, wrong.detail)
    return 'same recommendations: pass, other workers: fail; 0 s: pass, 301 s: fail'


def check_second_run():
    with fake() as f:
        first = f.run(real_hardware=True); hardware = {k: first['machine'][k] for k in bench.HARDWARE_FIELDS}
        assert all(hardware.values()) or not hardware['vram_mb'], hardware
        cmd = [sys.executable, '-X', 'utf8', '-B', str(ROOT / 'tools/benchmark_hardware.py'), *f.args()]
        started = time.monotonic(); r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', timeout=60); wall = time.monotonic() - started
        assert r.returncode == 0, r.stdout + r.stderr  # measuring would fail: the packet fixture is empty
        assert json.loads((f.out / 'benchmark.json').read_text(encoding='utf-8'))['reused'] and wall < 5, wall
    return f'exit 0 in {wall:.2f} s (limit 5)'


CHECKS = [('exact_curves', check_exact_curves), ('special_curves', check_special_curves), ('noisy_curves', check_noisy_curves), ('cost', check_cost),
          ('gpu_disk', check_gpu_disk), ('reuse', check_reuse), ('changes', check_changes), ('bad_records', check_bad_records),
          ('failures', check_failures), ('lab_checks', check_lab_checks), ('second_run', check_second_run)]


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--report', type=Path, default=ROOT / 'docs/validation/benchmark-search.json')
    a = p.parse_args(); results = {}
    total = len(CHECKS)
    for index, (name, check) in enumerate(CHECKS, 1):
        started = time.monotonic()
        if name == 'second_run' and sys.platform != 'win32':
            results[name] = dict(status='SKIP', detail='reads Windows hardware data')
        else:
            try: results[name] = dict(status='PASS', detail=check())
            except Exception as error: results[name] = dict(status='FAIL', detail=f'{type(error).__name__}: {error}')
        r = results[name]
        print(f'[{index}/{total}] {name}: {r["status"]} {r["detail"]} ({time.monotonic() - started:.1f}s)', flush=True)
    failed = [n for n, r in results.items() if r['status'] == 'FAIL']
    a.report.parent.mkdir(parents=True, exist_ok=True)
    a.report.write_text(json.dumps(dict(status='failed' if failed else 'passed', platform=sys.platform, not_measured_here=['real --full-scan comparison', '5 minute target'],
                                        checks=results), indent=2, ensure_ascii=False) + '\n', encoding='utf-8', newline='\n')
    print(f'{len(results) - len(failed)}/{len(results)} without failure; report: {a.report}')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
