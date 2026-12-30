"""Hardware benchmark and recommended run settings (T02).

Usage: python -B Simulation/tools/benchmark_hardware.py --output <new dir>
       [--fixture <packet fixture>] [--scenario <dense scenario>] [--gpu-seconds 60] [--disk-gb 2] [--runtime <exe>]

Writes <output>/benchmark.json (bastion.benchmark/1) and <output>/run-config-recommended.json.
Every item prints "[cpu] / [gpu] / [ram] / [disk]" progress lines with a percentage.

Recommendation rules (fixed; also written into benchmark.json "rules" and 03):
  floor_pow2(x)    = largest power of two <= x (1 when x < 1)
  consumer_workers = knee_workers: the fewest workers reaching >= 85 % of the best replay throughput
  Every measurement is repeated REPEATS (3) times and the median is used.
  capture_capacity = clamp(floor_pow2(vram_mb * 0.25 / 8), 8, 128); 32 when VRAM is unknown
                     (one 1024x1024 capture readback is about 8 MB; a quarter of VRAM for readbacks)
  spool_capacity   = clamp(floor_pow2(ram_total_mb * 0.10 / 8), 64, 4096)
                     (one packet is about 8 MB; a tenth of RAM for queued packets)
  parallel_worlds  = max(1, min(cpu, gpu, ram, disk limits)):
      cpu  = floor(logical_cores / (consumer_workers + 2))
      gpu  = floor(90 / max(gpu_util_mean_pct, 1))
      ram  = floor(ram_total_mb * 0.8 / max(world_peak_mb, 1))
      disk = floor(disk_mb_per_s / max(captures_per_s * 0.5, 1e-9))   (about 0.5 MB written per capture, T05)
  bottleneck       = the limit with the smallest value (ties in the order cpu, gpu, ram, disk)
Only totals and measured rates are used (not momentary free memory), so two runs on one machine agree.
"""
import argparse
import copy
import ctypes
import json
import math
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.run_config import load_run_config  # noqa: E402

DEFAULT_FIXTURE = ROOT / 'outputs/autonomous-fixtures/packets-t01-50x500-60s'
DEFAULT_SCENARIO = ROOT / 'outputs/t01-tracer-20261106b/scenario.json'
REPEATS = 3
FIXTURE_SECONDS = 20
FIXTURE_PACKETS = 300
RULES = [
    'consumer_workers = knee_workers (fewest workers reaching >= 85% of the best replay throughput)',
    'every measurement (each worker count, the GPU run, the disk write) is repeated 3 times; the median is used',
    'capture_capacity = clamp(floor_pow2(vram_mb * 0.25 / 8), 8, 128); 32 when VRAM is unknown (8 MB per capture readback)',
    'spool_capacity = clamp(floor_pow2(ram_total_mb * 0.10 / 8), 64, 4096) (8 MB per packet)',
    'parallel_worlds = max(1, min(cpu = floor(logical_cores/(consumer_workers+2)), gpu = floor(90/max(gpu_util_mean_pct,1)), '
    'ram = floor(ram_total_mb*0.8/max(world_peak_mb,1)), disk = floor(disk_mb_per_s/max(captures_per_s*0.5,1e-9))))',
    'bottleneck = the parallel_worlds limit with the smallest value (ties: cpu, gpu, ram, disk)',
    'only totals and measured rates are used, so repeated runs on one machine give the same recommendations',
]


def progress(item, done, total, note=''):
    pct = 100.0 * done / total if total else 100.0
    print(f'[{item}] {done}/{total} {pct:.0f}% {note}'.rstrip(), flush=True)


def floor_pow2(x):
    return 1 if x < 1 else 2 ** int(math.floor(math.log2(x)))


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong), ('ullTotalPhys', ctypes.c_ulonglong),
                ('ullAvailPhys', ctypes.c_ulonglong), ('ullTotalPageFile', ctypes.c_ulonglong), ('ullAvailPageFile', ctypes.c_ulonglong),
                ('ullTotalVirtual', ctypes.c_ulonglong), ('ullAvailVirtual', ctypes.c_ulonglong), ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]


def memory_mb():
    m = MEMORYSTATUSEX(); m.dwLength = ctypes.sizeof(m)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.ullTotalPhys / 2**20, m.ullAvailPhys / 2**20


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [('cb', ctypes.c_ulong), ('PageFaultCount', ctypes.c_ulong), ('PeakWorkingSetSize', ctypes.c_size_t),
                ('WorkingSetSize', ctypes.c_size_t), ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
                ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t)]


def working_set_mb(pid):
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    k32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESS_MEMORY_COUNTERS), ctypes.c_ulong]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = k32.OpenProcess(0x1000 | 0x0010, False, int(pid))
    if not handle:
        return 0.0
    try:
        c = PROCESS_MEMORY_COUNTERS(); c.cb = ctypes.sizeof(c)
        if not k32.K32GetProcessMemoryInfo(handle, ctypes.byref(c), c.cb):
            return 0.0
        return c.WorkingSetSize / 2**20
    finally:
        k32.CloseHandle(handle)


def reg_string(path, name):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            return str(winreg.QueryValueEx(key, name)[0]).strip()
    except OSError:
        return ''


def nvidia_smi(query):
    exe = shutil.which('nvidia-smi')
    if not exe:
        return None
    try:
        out = subprocess.run([exe, f'--query-gpu={query}', '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=10)
        if out.returncode != 0 or not out.stdout.strip():
            return None
        return [x.strip() for x in out.stdout.strip().splitlines()[0].split(',')]
    except (OSError, subprocess.SubprocessError):
        return None


def machine_info():
    cpu = reg_string(r'HARDWARE\DESCRIPTION\System\CentralProcessor\0', 'ProcessorNameString') or 'unknown CPU'
    total, _ = memory_mb()
    smi = nvidia_smi('name,memory.total')
    if smi:
        gpu, vram = smi[0], float(smi[1])
    else:
        gpu = reg_string(r'SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0000', 'DriverDesc') or 'unknown GPU'
        vram = 0.0
    return dict(cpu=cpu, logical_cores=os.cpu_count() or 1, gpu=gpu, vram_mb=vram, ram_total_mb=round(total, 1))


def worker_points(cores):
    pts, w = [], 1
    while w <= cores:
        pts.append(w); w *= 2
    if pts[-1] != cores:
        pts.append(cores)
    return pts


def ensure_default_inputs(fixture, scenario, output, runtime):
    """The default scenario and packet fixture are generated outputs, not in git: build them on a new computer."""
    if scenario == DEFAULT_SCENARIO.resolve() and not scenario.is_file():
        print(f'[inputs] building the 50x500 benchmark scenario: {scenario}', flush=True)
        from tools.build_population_campaign import build
        # Same folder depth as DEFAULT_SCENARIO, so the relative package paths inside the scenario stay valid.
        campaign = scenario.parent.parent / f'{output.name}-campaign'
        build(campaign)
        scenario.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(campaign / 'world-01.json', scenario)
    if fixture == DEFAULT_FIXTURE.resolve() and not (fixture / 'fixture.json').is_file():
        if fixture.exists():
            raise RuntimeError(f'Incomplete packet fixture (an earlier attempt was interrupted); move it away and retry: {fixture}')
        print(f'[inputs] recording {FIXTURE_PACKETS} packets for the CPU benchmark (about 2.4 GB): {fixture}', flush=True)
        cmd = [sys.executable, '-B', str(ROOT / 'tools/run_autonomous_world.py'), '--scenario', str(scenario),
               '--output', str(output / 'fixture-run'), '--duration', str(FIXTURE_SECONDS),
               '--keep-packets', str(FIXTURE_PACKETS), '--fixture-dir', str(fixture), '--allow-dirty']
        if runtime:
            cmd += ['--runtime', str(runtime)]
        subprocess.run(cmd, check=True)


def bench_cpu(fixture, output, cores):
    from tools.bench_consumer import replay
    points = []
    workers = worker_points(cores)
    total = len(workers) * REPEATS
    for i, w in enumerate(workers):
        rates = []
        for k in range(REPEATS):
            progress('cpu', i * REPEATS + k, total, f'replaying fixture with {w} workers (repeat {k + 1})')
            r = replay(fixture, output / 'cpu' / f'w{w:02d}-r{k + 1}', w)
            rates.append(float(r['packets_per_s']))
        points.append(dict(workers=w, packets_per_s=statistics.median(rates), repeats=rates))
    progress('cpu', total, total, 'done')
    best = max(p['packets_per_s'] for p in points)
    knee = min(p['workers'] for p in points if p['packets_per_s'] >= 0.85 * best)
    packets = json.loads((Path(fixture) / 'fixture.json').read_text(encoding='utf-8')).get('packets')
    return dict(fixture=str(fixture), packets=packets, points=points, knee_workers=knee, max_packets_per_s=best)


def bench_gpu_ram(scenario, output, seconds, runtime):
    runs = [bench_gpu_ram_once(scenario, output, seconds, runtime, k) for k in range(REPEATS)]
    gpu = dict(runs[0][0])
    for key in ('captures', 'captures_per_s', 'gpu_util_mean_pct', 'vram_used_peak_mb'):
        gpu[key] = statistics.median(r[0][key] for r in runs)
    gpu['repeats'] = [r[0] for r in runs]
    return gpu, statistics.median(r[1] for r in runs)


def bench_gpu_ram_once(scenario, output, seconds, runtime, k):
    run_dir = output / f'gpu-run-{k + 1}'
    cmd = [sys.executable, '-B', str(ROOT / 'tools/run_autonomous_world.py'), '--scenario', str(scenario), '--output', str(run_dir),
           '--duration', str(seconds), '--config', str(ROOT / 'contracts/run-config-default.json'), '--discard-packets', '--allow-dirty']
    if runtime:
        cmd += ['--runtime', str(runtime)]
    log_out = (output / f'gpu-run-{k + 1}.stdout.log').open('wb'); log_err = (output / f'gpu-run-{k + 1}.stderr.log').open('wb')
    proc = subprocess.Popen(cmd, stdout=log_out, stderr=log_err)
    utils, vram_used, peak, started = [], [], 0.0, time.monotonic()
    unreal_pid = None
    while proc.poll() is None:
        time.sleep(1.0)
        if unreal_pid is None and (run_dir / 'native-process.json').is_file():
            try:
                unreal_pid = json.loads((run_dir / 'native-process.json').read_text(encoding='utf-8'))['pid']
            except (OSError, ValueError, KeyError):
                pass
        smi = nvidia_smi('utilization.gpu,memory.used')
        if smi and unreal_pid is not None:
            utils.append(float(smi[0])); vram_used.append(float(smi[1]))
        ws = working_set_mb(proc.pid) + (working_set_mb(unreal_pid) if unreal_pid else 0.0)
        peak = max(peak, ws)
        elapsed = 0.0
        prog = run_dir / 'native/progress.json'
        if prog.is_file():
            try:
                elapsed = float(json.loads(prog.read_text(encoding='utf-8')).get('elapsed_s', 0))
            except (OSError, ValueError):
                pass
        progress('gpu', k * seconds + round(elapsed), REPEATS * seconds, f'run {k + 1}: world {elapsed:.0f}/{seconds:.0f} s')
        progress('ram', k * seconds + round(elapsed), REPEATS * seconds, f'run {k + 1}: peak working set {peak:.0f} MB')
    log_out.close(); log_err.close()
    if proc.returncode != 0:
        raise RuntimeError(f'GPU benchmark run failed (exit {proc.returncode}); see {output / f"gpu-run-{k + 1}.stderr.log"}')
    manifest = json.loads((run_dir / 'manifest.json').read_text(encoding='utf-8'))
    native = manifest['native_session']
    captures = int(native['captures'])
    gpu = dict(scenario=str(scenario), seconds=seconds, captures=captures,
               captures_per_s=captures / max(float(native['wall_s']), 1e-9),
               gpu_util_mean_pct=sum(utils) / len(utils) if utils else 0.0,
               vram_used_peak_mb=max(vram_used) if vram_used else 0.0)
    progress('gpu', (k + 1) * seconds, REPEATS * seconds, f'run {k + 1} done')
    progress('ram', (k + 1) * seconds, REPEATS * seconds, f'run {k + 1} done')
    return gpu, peak


def bench_disk(output, gb):
    rates = [bench_disk_once(output, gb, k) for k in range(REPEATS)]
    path = output / '_rejected' / 'disk-test.bin'
    n = max(1, int(round(gb * 1024 / 64)))
    return dict(path=str(path), written_mb=n * 64, mb_per_s=statistics.median(rates), repeats=rates,
                free_gb=shutil.disk_usage(output).free / 1e9)


def bench_disk_once(output, gb, k):
    folder = output / '_rejected'; folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'disk-test.bin'
    chunk = os.urandom(64 * 2**20)
    n = max(1, int(round(gb * 1024 / 64)))
    started = time.monotonic()
    with path.open('wb', buffering=0) as f:
        for i in range(n):
            f.write(chunk)
            if i % 4 == 0:
                progress('disk', k * n + i, REPEATS * n, f'sequential write (repeat {k + 1})')
        os.fsync(f.fileno())
    wall = time.monotonic() - started
    written = n * 64
    with path.open('wb'):
        pass  # truncate the test file to 0 bytes (never delete)
    progress('disk', (k + 1) * n, REPEATS * n, f'repeat {k + 1} done')
    return written / max(wall, 1e-9)


def recommend(machine, cpu, gpu, ram, disk):
    workers = int(cpu['knee_workers'])
    vram = machine['vram_mb']
    capture = 32 if vram <= 0 else min(128, max(8, floor_pow2(vram * 0.25 / 8)))
    spool = min(4096, max(64, floor_pow2(machine['ram_total_mb'] * 0.10 / 8)))
    limits = {
        'cpu': math.floor(machine['logical_cores'] / (workers + 2)),
        'gpu': math.floor(90 / max(gpu['gpu_util_mean_pct'], 1.0)),
        'ram': math.floor(machine['ram_total_mb'] * 0.8 / max(ram['world_peak_mb'], 1.0)),
        'disk': math.floor(disk['mb_per_s'] / max(gpu['captures_per_s'] * 0.5, 1e-9)),
    }
    bottleneck = min(limits, key=lambda k: (limits[k], ['cpu', 'gpu', 'ram', 'disk'].index(k)))
    return dict(consumer_workers=workers, capture_capacity=int(capture), spool_capacity=int(spool),
                parallel_worlds=int(max(1, limits[bottleneck])), bottleneck=bottleneck), limits


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--fixture', type=Path, default=DEFAULT_FIXTURE)
    p.add_argument('--scenario', type=Path, default=DEFAULT_SCENARIO)
    p.add_argument('--gpu-seconds', type=float, default=60.0)
    p.add_argument('--disk-gb', type=float, default=2.0)
    p.add_argument('--runtime', type=Path, default=None)
    p.add_argument('--repeats', type=int, default=3, help='repetitions per measurement (median); 1 for a quick local check')
    a = p.parse_args()
    global REPEATS
    REPEATS = max(1, a.repeats)
    out = a.output.resolve()
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f'Output folder must be new or empty: {out}')
    out.mkdir(parents=True, exist_ok=True)
    machine = machine_info()
    _, available = memory_mb()
    print(f'machine: {machine}', flush=True)
    ensure_default_inputs(a.fixture.resolve(), a.scenario.resolve(), out, a.runtime)
    cpu = bench_cpu(a.fixture.resolve(), out, machine['logical_cores'])
    gpu, peak = bench_gpu_ram(a.scenario.resolve(), out, a.gpu_seconds, a.runtime)
    ram = dict(world_peak_mb=peak, available_mb=available)
    disk = bench_disk(out, a.disk_gb)
    recs, limits = recommend(machine, cpu, gpu, ram, disk)
    data = dict(schema='bastion.benchmark/1', machine=machine, cpu=cpu, gpu=gpu, ram=ram, disk=disk,
                recommendations=recs, parallel_world_limits=limits, rules=RULES)
    (out / 'benchmark.json').write_text(json.dumps(data, indent=2), encoding='utf-8')
    cfg, _ = load_run_config(None)
    cfg = copy.deepcopy(cfg); cfg['consumer']['workers'] = recs['consumer_workers']
    (out / 'run-config-recommended.json').write_text(json.dumps(cfg, indent=2), encoding='utf-8')
    print(json.dumps(dict(benchmark=str(out / 'benchmark.json'), recommendations=recs, limits=limits)), flush=True)


if __name__ == '__main__':
    main()
