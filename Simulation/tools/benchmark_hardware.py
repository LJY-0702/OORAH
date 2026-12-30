"""Hardware benchmark and recommended run settings (T02, T26).

Usage: python -B Simulation/tools/benchmark_hardware.py --output <new dir> [--force | --full-scan]
       [--fixture <packet fixture>] [--scenario <dense scenario>] [--gpu-seconds 60] [--disk-gb 2] [--runtime <exe>]

Writes <output>/benchmark.json (bastion.benchmark/1) and <output>/run-config-recommended.json.
Progress has three stages: cpu, "gpu + ram" (measured in the same runs) and disk; each extra round starts its stage again.

What is measured
  The hardware gives a guess of the worker count. Only the full scan's points around it are replayed, and further points
  until neither the best nor the chosen point can lie outside (search_workers). Everything is measured once; what lies
  within CLOSE (10 %) of changing the recommendation is measured REPEATS (3) times and the median is used.
  --full-scan measures every point, the GPU run and the disk write REPEATS times.
Hardware records
  Each result is kept in outputs/hardware-records/. The same computer with the same hardware, runtime, rules and settings
  gets it back without measuring; --force and --full-scan always measure. Records of other computers (copy the file
  into the folder) only move the guess. Raise RULES_VERSION when old results no longer hold, for example after a change
  of the consumer's speed.

Recommendation rules (fixed; also written into benchmark.json "rules" and 03):
  floor_pow2(x)    = largest power of two <= x (1 when x < 1)
  consumer_workers = knee_workers: the fewest workers reaching >= 85 % of the best replay throughput (at most 60)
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
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter.provenance import progress, progress_env, sha256_file  # noqa: E402
from tools.run_config import MAX_WORKER_PROCESSES, load_run_config  # noqa: E402

DEFAULT_FIXTURE = ROOT / 'outputs/autonomous-fixtures/packets-t01-50x500-60s'
# The runner's own default (run_autonomous_world.py --runtime)
DEFAULT_RUNTIME = ROOT / 'dist/runtime-autonomous-async-v8/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe'
DEFAULT_SCENARIO = ROOT / 'outputs/t01-tracer-20261106b/scenario.json'
RECORDS = ROOT / 'outputs/hardware-records'
RECORD_SCHEMA = 'bastion.hardware-record/1'
RULES_VERSION = 2
REPEATS = 3
KNEE = 0.85
CLOSE = 0.10
HARDWARE_FIELDS = ('cpu', 'physical_cores', 'logical_cores', 'gpu', 'vram_mb', 'ram_total_mb', 'disk_model', 'disk_total_gb')
FIXTURE_SECONDS = 20
FIXTURE_PACKETS = 300
RULES = [
    'consumer_workers = knee_workers (fewest workers reaching >= 85% of the best replay throughput, at most 60)',
    'replayed worker counts: the full scan points around the guess, further out while the best or the chosen point could lie outside',
    'every measurement is taken once; it is taken 3 times (median) when a change of 10% could change the recommendation; '
    '--full-scan takes every point 3 times',
    'capture_capacity = clamp(floor_pow2(vram_mb * 0.25 / 8), 8, 128); 32 when VRAM is unknown (8 MB per capture readback)',
    'spool_capacity = clamp(floor_pow2(ram_total_mb * 0.10 / 8), 64, 4096) (8 MB per packet)',
    'parallel_worlds = max(1, min(cpu = floor(logical_cores/(consumer_workers+2)), gpu = floor(90/max(gpu_util_mean_pct,1)), '
    'ram = floor(ram_total_mb*0.8/max(world_peak_mb,1)), disk = floor(disk_mb_per_s/max(captures_per_s*0.5,1e-9))))',
    'bottleneck = the parallel_worlds limit with the smallest value (ties: cpu, gpu, ram, disk)',
    'only totals and measured rates are used, so repeated runs on one machine give the same recommendations',
]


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


def disk_model(folder):
    """Name of the drive that holds folder; '' when Windows does not tell (network or combined drives)."""
    k32 = ctypes.WinDLL('kernel32')
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p]
    k32.DeviceIoControl.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                                    ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = k32.CreateFileW('\\\\.\\' + folder.drive, 0, 3, None, 3, 0, None)  # no access rights needed to ask for the name
    if handle in (None, ctypes.c_void_p(-1).value):
        return ''
    try:
        query, out, size = (ctypes.c_ulong * 3)(), ctypes.create_string_buffer(1024), ctypes.c_ulong()
        if not k32.DeviceIoControl(handle, 0x2D1400, query, 12, out, 1024, ctypes.byref(size), None):  # IOCTL_STORAGE_QUERY_PROPERTY
            return ''
        # STORAGE_DEVICE_DESCRIPTOR: offsets of the vendor and product names at bytes 12 and 16
        offsets = [int.from_bytes(out.raw[i:i + 4], 'little') for i in (12, 16)]
        return ' '.join(ctypes.string_at(ctypes.addressof(out) + o).decode('ascii', 'replace').strip() for o in offsets if 0 < o < 1024).strip()
    finally:
        k32.CloseHandle(handle)


def physical_cores():
    size = ctypes.c_ulong(0); get = ctypes.windll.kernel32.GetLogicalProcessorInformationEx
    get(0, None, ctypes.byref(size))  # 0 = one entry per physical core
    buffer = ctypes.create_string_buffer(size.value)
    if not size.value or not get(0, buffer, ctypes.byref(size)):
        return 0
    count = at = 0
    while at < size.value:
        count += 1; at += int.from_bytes(buffer.raw[at + 4:at + 8], 'little')
    return count


def machine_info(folder):
    """Hardware of this computer; folder is on the drive that will be measured."""
    cpu = reg_string(r'HARDWARE\DESCRIPTION\System\CentralProcessor\0', 'ProcessorNameString') or 'unknown CPU'
    total, _ = memory_mb()
    smi = nvidia_smi('name,memory.total')
    if smi:
        gpu, vram = smi[0], float(smi[1])
    else:
        gpu = reg_string(r'SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0000', 'DriverDesc') or 'unknown GPU'
        vram = 0.0
    return dict(cpu=cpu, physical_cores=physical_cores(), logical_cores=os.cpu_count() or 1, gpu=gpu, vram_mb=vram, ram_total_mb=round(total, 1),
                disk_model=disk_model(folder), disk_total_gb=round(shutil.disk_usage(folder).total / 1e9, 1))


def computer_id():
    """Tells computers of the same model apart; '' when Windows gives no id. Only a hash is stored."""
    guid = reg_string(r'SOFTWARE\Microsoft\Cryptography', 'MachineGuid')
    return hashlib.sha256(f'{guid}/{platform.node()}'.encode()).hexdigest() if guid else ''  # copied disk images share the GUID


def runtime_id(exe):
    """SHA-256 of the program and of its content list; '' when it is missing."""
    if not exe.is_file():
        return ''
    paks = exe.parents[2] / 'Content/Paks' if len(exe.parents) > 2 else exe / 'none'
    # The .utoc files hold the hashes of the large .ucas files, so those need no reading.
    content = [(p.name, p.stat().st_size, sha256_file(p) if p.suffix == '.utoc' else '') for p in sorted(paks.glob('*'))]
    return hashlib.sha256(json.dumps([sha256_file(exe), content]).encode()).hexdigest()


# ------------------------------------------------------------------------------------------------ hardware records

def record_key(machine, computer, runtime, settings):
    """Everything that must be the same for an old result to hold; None when the computer or the runtime is unknown."""
    if not computer or not runtime:
        return None
    hardware = {k: machine[k] for k in HARDWARE_FIELDS}
    hardware['ram_total_mb'] = round(machine['ram_total_mb'] / 1024) * 1024  # the reported total moves by a few MB with the firmware
    return dict(computer=computer, hardware=hardware, runtime=runtime, rules_version=RULES_VERSION, rules=RULES, settings=settings)


def record_checksum(record):
    return hashlib.sha256(json.dumps({k: v for k, v in record.items() if k != 'sha256'}, sort_keys=True).encode()).hexdigest()


def record_path(folder, key):
    name = re.sub(r'[^A-Za-z0-9]+', '-', key['hardware']['cpu']).strip('-')[:40]
    return folder / f'{name}-{hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:16]}.json'


def read_record(path):
    """A complete, undamaged record, whose recommendations follow from its measurements; ValueError otherwise."""
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
        if record['schema'] != RECORD_SCHEMA or record['sha256'] != record_checksum(record):
            raise ValueError('格式或檢查碼不符')
        b = record['benchmark']; cpu = b['cpu']
        knee = summarise_cpu({p['workers']: p['repeats'] for p in cpu['points']})
        if any(cpu[k] != v for k, v in knee.items()) or b['schema'] != 'bastion.benchmark/1' or not b['measured_at'] or not b['rules']:
            raise ValueError('內容前後不一致')
        if (b['recommendations'], b['parallel_world_limits']) != recommend(b['machine'], cpu, b['gpu'], b['ram'], b['disk']):
            raise ValueError('建議值和量測值不一致')
        hardware = record['key']['hardware']
        if set(hardware) != set(HARDWARE_FIELDS) or not hardware['logical_cores'] == b['machine']['logical_cores'] >= 1:
            raise ValueError('硬體欄位不完整')
        return record
    except KeyError as error:
        raise ValueError(f'缺少欄位 {error}') from error
    except (OSError, ArithmeticError, AttributeError, TypeError, ValueError) as error:
        raise ValueError(str(error)) from error


def load_records(folder):
    """Every usable record of any computer, for the guess only."""
    found = []
    for path in sorted(folder.glob('*.json')):
        try:
            found.append(read_record(path))
        except ValueError:
            pass
    return found


def find_result(path, key):
    """The benchmark of this very computer and setup, or None. Says why an existing file cannot be used."""
    if not path.is_file():
        return None
    try:
        record = read_record(path)
        if record['key'] != key:
            raise ValueError('是別台電腦或別的設定的紀錄')
        return record['benchmark']
    except ValueError as error:
        print(f'硬體對照紀錄不能用，重新量測：{path}（{error}）', flush=True)
        return None


def save_record(path, key, benchmark):
    record = dict(schema=RECORD_SCHEMA, key=key, benchmark=benchmark)
    record['sha256'] = record_checksum(record)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(record, indent=2), encoding='utf-8')
        os.replace(temporary, path)
    except OSError as error:
        print(f'跑分成功，但硬體對照紀錄存不進去，下次會重新量測：{error}', flush=True)


def retire_record(path):
    """Before measuring again: a benchmark that then fails must not be answered with the old result next time."""
    if path.is_file():
        os.replace(path, path.with_name(f'{path.stem}.previous-{datetime.now():%Y%m%d-%H%M%S-%f}.json'))


# ------------------------------------------------------------------------------------------------ CPU: which worker counts

def worker_points(cores):
    cores = min(cores, MAX_WORKER_PROCESSES)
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
        subprocess.run(cmd, check=True, env=progress_env())


def guess_workers(machine, records):
    """Half the logical cores, or the share of them that the most similar measured computer uses (inference)."""
    cores, share = machine['logical_cores'], 0.5
    if records:
        def distance(record):
            other = record['key']['hardware']
            return other['cpu'] != machine['cpu'], abs(math.log(other['logical_cores'] / cores))
        nearest = min(sorted(records, key=lambda r: r['benchmark']['measured_at'], reverse=True), key=distance)  # newest of equals
        share = nearest['benchmark']['cpu']['knee_workers'] / nearest['key']['hardware']['logical_cores']
    return min(MAX_WORKER_PROCESSES, max(1, round(cores * share)))


def summarise_cpu(rates):
    """rates: {workers: [packets per second, ...]}"""
    points = [dict(workers=w, packets_per_s=statistics.median(r), repeats=list(r)) for w, r in sorted(rates.items())]
    best = max(p['packets_per_s'] for p in points)
    return dict(points=points, knee_workers=min(p['workers'] for p in points if p['packets_per_s'] >= KNEE * best), max_packets_per_s=best)


def search_workers(measure, cores, guess, repeats):
    """Find the worker count the full scan would choose, with few replays. measure([workers, ...]) returns the rates.

    Starts with the full scan's point nearest to the guess and its two neighbours (about g/2, g and 2g). An end of the
    measured range is final only when it is clear of mattering by more than CLOSE: the upper end below the best rate, the
    lower end below the KNEE line. Then every point that could move the choice, and the points that set the line, are
    repeated. This equals the full scan as long as the throughput rises to one peak or plateau and then falls."""
    grid = worker_points(cores)
    middle = min(range(len(grid)), key=lambda i: abs(math.log(grid[i] / guess)))
    low, high = max(0, middle - 1), min(len(grid) - 1, middle + 1)
    rates, todo = {}, grid[low:high + 1]
    while todo:
        for w, rate in zip(todo, measure(todo)):
            rates.setdefault(w, []).append(rate)
        now = {w: statistics.median(r) for w, r in rates.items()}
        best = max(now.values()); line = KNEE * best
        todo = []
        if high + 1 < len(grid) and now[grid[high]] >= (1 - CLOSE) * best:
            high += 1; todo.append(grid[high])
        if low > 0 and now[grid[low]] >= (1 - CLOSE) * line:
            low -= 1; todo.append(grid[low])
        if todo:
            continue
        chosen = min(w for w in now if now[w] >= line)
        close = {w for w in now if w <= chosen and abs(now[w] - line) <= CLOSE * line}
        if close:
            close |= {w for w in now if now[w] >= (1 - CLOSE) * best}  # these set the line
            todo = [w for w in sorted(close) for _ in range(repeats - len(rates[w]))]
    return rates


def bench_cpu(fixture, output, cores, guess=None, full_scan=False):
    from tools.bench_consumer import replay
    taken = {}

    def measure(workers):
        found = []
        for i, w in enumerate(workers):
            taken[w] = taken.get(w, 0) + 1
            progress('cpu', i, len(workers), f'{w} 個工作程序，第 {taken[w]} 次')
            found.append(float(replay(fixture, output / 'cpu' / f'w{w:02d}-r{taken[w]}', w)['packets_per_s']))
        progress('cpu', len(workers), len(workers))
        return found

    guess = guess or guess_workers(dict(logical_cores=cores), [])
    if full_scan:
        rates, plan = {}, [w for w in worker_points(cores) for _ in range(REPEATS)]
        for w, rate in zip(plan, measure(plan)):
            rates.setdefault(w, []).append(rate)
    else:
        rates = search_workers(measure, cores, guess, REPEATS)
    packets = json.loads((Path(fixture) / 'fixture.json').read_text(encoding='utf-8')).get('packets')
    return dict(fixture=str(fixture), packets=packets, guess_workers=guess, **summarise_cpu(rates))


# ------------------------------------------------------------------------------------------------ GPU, RAM, disk

def summarise_gpu(runs):
    gpu = dict(runs[0][0])
    for key in ('captures', 'captures_per_s', 'gpu_util_mean_pct', 'vram_used_peak_mb'):
        gpu[key] = statistics.median(r[0][key] for r in runs)
    gpu['repeats'] = [r[0] for r in runs]
    return gpu, statistics.median(r[1] for r in runs)


def bench_gpu_disk(machine, cpu, scenario, output, seconds, runtime, gb, available, full_scan=False):
    """One GPU run and one disk write; REPEATS of them only where the result is close to a rule's threshold."""
    runs, rates = [], []

    def measure(part):
        n = (REPEATS if full_scan else 1) if not (runs if part == 'gpu' else rates) else REPEATS - 1
        for i in range(n):
            if part == 'gpu':
                runs.append(bench_gpu_ram_once(scenario, output, seconds, runtime, len(runs), i, n))
            else:
                rates.append(bench_disk_once(output, gb, len(rates), i, n))

    def result():
        gpu, peak = summarise_gpu(runs)
        disk = dict(path=str(output / '_rejected' / 'disk-test.bin'), written_mb=disk_chunks(gb) * 64, mb_per_s=statistics.median(rates),
                    repeats=list(rates), free_gb=shutil.disk_usage(output).free / 1e9)
        return gpu, dict(world_peak_mb=peak, available_mb=available), disk

    measure('gpu'); measure('disk')
    while True:
        gpu, ram, disk = result()
        close = close_to_threshold(machine, cpu, gpu, ram, disk)
        again = [p for p, taken in (('gpu', runs), ('disk', rates)) if p in close and len(taken) < REPEATS]
        if not again:
            return gpu, ram, disk
        measure(again[0])


def close_to_threshold(machine, cpu, gpu, ram, disk):
    """Which of 'gpu' and 'disk' measured something within CLOSE of a value that gives another recommendation."""
    base, _ = recommend(machine, cpu, gpu, ram, disk)
    found = set()
    for part, section, key in (('gpu', 'gpu', 'gpu_util_mean_pct'), ('gpu', 'gpu', 'captures_per_s'), ('gpu', 'ram', 'world_peak_mb'), ('disk', 'disk', 'mb_per_s')):
        for factor in (1 / (1 + CLOSE), 1 / (1 - CLOSE)):
            v = dict(gpu=gpu, ram=ram, disk=disk); v[section] = dict(v[section], **{key: v[section][key] * factor})
            if recommend(machine, cpu, v['gpu'], v['ram'], v['disk'])[0] != base:
                found.add(part)
    return found


def bench_gpu_ram_once(scenario, output, seconds, runtime, k, i, n):
    """k numbers the run folder; i of n is the place in this round, for the progress line."""
    run_dir = output / f'gpu-run-{k + 1}'
    cmd = [sys.executable, '-B', str(ROOT / 'tools/run_autonomous_world.py'), '--scenario', str(scenario), '--output', str(run_dir),
           '--duration', str(seconds), '--config', str(ROOT / 'contracts/run-config-default.json'), '--discard-packets', '--allow-dirty']
    if runtime:
        cmd += ['--runtime', str(runtime)]
    log_out = (output / f'gpu-run-{k + 1}.stdout.log').open('wb'); log_err = (output / f'gpu-run-{k + 1}.stderr.log').open('wb')
    proc = subprocess.Popen(cmd, stdout=log_out, stderr=log_err)
    utils, vram_used, peak, started = [], [], 0.0, time.monotonic()
    unreal_pid, elapsed = None, 0.0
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
        prog = run_dir / 'native/progress.json'
        if prog.is_file():
            try:
                elapsed = float(json.loads(prog.read_text(encoding='utf-8')).get('elapsed_s', 0))
            except (OSError, ValueError):
                pass
        # 100 % only after the last run has been read
        progress('gpu + ram', i * seconds + min(elapsed, 0.99 * seconds), n * seconds, f'第 {k + 1} 次，記憶體峰值 {peak:.0f} MB')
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
    progress('gpu + ram', (i + 1) * seconds, n * seconds)
    return gpu, peak


def disk_chunks(gb):
    return max(1, int(round(gb * 1024 / 64)))


def bench_disk_once(output, gb, k, i, n):
    folder = output / '_rejected'; folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'disk-test.bin'
    chunk = os.urandom(64 * 2**20)
    chunks = disk_chunks(gb)
    started = time.monotonic()
    with path.open('wb', buffering=0) as f:
        for c in range(chunks):
            f.write(chunk)
            if c % 4 == 0:
                progress('disk', i * chunks + c, n * chunks, f'循序寫入，第 {k + 1} 次')
        os.fsync(f.fileno())
    wall = time.monotonic() - started
    with path.open('wb'):
        pass  # truncate the test file to 0 bytes (never delete)
    progress('disk', (i + 1) * chunks, n * chunks)
    return chunks * 64 / max(wall, 1e-9)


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


def write_result(out, data):
    """The run config first: benchmark.json appears last, when everything is there."""
    cfg, _ = load_run_config(None)
    cfg = copy.deepcopy(cfg); cfg['consumer']['workers'] = data['recommendations']['consumer_workers']
    (out / 'run-config-recommended.json').write_text(json.dumps(cfg, indent=2), encoding='utf-8')
    (out / 'benchmark.json').write_text(json.dumps(data, indent=2), encoding='utf-8')
    print(json.dumps(dict(benchmark=str(out / 'benchmark.json'), recommendations=data['recommendations'], limits=data['parallel_world_limits'])), flush=True)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--fixture', type=Path, default=DEFAULT_FIXTURE)
    p.add_argument('--scenario', type=Path, default=DEFAULT_SCENARIO)
    p.add_argument('--gpu-seconds', type=float, default=60.0)
    p.add_argument('--disk-gb', type=float, default=2.0)
    p.add_argument('--runtime', type=Path, default=None)
    p.add_argument('--repeats', type=int, default=3, help='most repetitions of one measurement (median); 1 for a quick local check')
    p.add_argument('--force', action='store_true', help='measure again even when this computer already has a result')
    p.add_argument('--full-scan', action='store_true', help='measure every worker count, the GPU and the disk 3 times (about 15 min), to check the short way')
    p.add_argument('--records', type=Path, default=RECORDS, help='folder of the hardware records')
    a = p.parse_args(argv)
    global REPEATS
    REPEATS = max(1, a.repeats)
    out = a.output.resolve()
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f'Output folder must be new or empty: {out}')
    out.mkdir(parents=True, exist_ok=True)
    fixture, scenario, records = a.fixture.resolve(), a.scenario.resolve(), a.records.resolve()
    machine = machine_info(out)
    print(f'machine: {machine}', flush=True)
    settings = dict(gpu_seconds=a.gpu_seconds, disk_gb=a.disk_gb, repeats=REPEATS, fixture=str(fixture), scenario=str(scenario))
    key = record_key(machine, computer_id(), runtime_id((a.runtime or DEFAULT_RUNTIME).resolve()), settings)
    mine = record_path(records, key) if key else None
    if mine and not a.force and not a.full_scan:
        old = find_result(mine, key)
        if old:
            print(f'硬體、runtime 與規則都沒變，沿用 {old["measured_at"]} 的跑分結果（--force 可重新量測）：{mine}', flush=True)
            write_result(out, dict(old, reused=dict(record=str(mine), measured_at=old['measured_at'])))
            return
    guess = guess_workers(machine, load_records(records))
    if mine:
        retire_record(mine)
    _, available = memory_mb()
    begun = time.monotonic()
    ensure_default_inputs(fixture, scenario, out, a.runtime)
    started = time.monotonic()
    cpu = bench_cpu(fixture, out, machine['logical_cores'], guess, a.full_scan)
    gpu, ram, disk = bench_gpu_disk(machine, cpu, scenario, out, a.gpu_seconds, a.runtime, a.disk_gb, available, a.full_scan)
    recs, limits = recommend(machine, cpu, gpu, ram, disk)
    data = dict(schema='bastion.benchmark/1', machine=machine, cpu=cpu, gpu=gpu, ram=ram, disk=disk,
                recommendations=recs, parallel_world_limits=limits, rules=RULES, rules_version=RULES_VERSION,
                scan='full' if a.full_scan else 'narrowed', measured_at=datetime.now().astimezone().isoformat(timespec='seconds'),
                inputs_s=round(started - begun, 1), wall_s=round(time.monotonic() - started, 1))
    write_result(out, data)
    if mine:
        save_record(mine, key, data)


if __name__ == '__main__':
    main()
