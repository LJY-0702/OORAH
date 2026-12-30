"""Calls the C++ core in od/cpp (M1 to M3 for Windows and Android). The Python modules stay the reference and the default.

The library is built on first use with CMake and the C++ compiler of the system and kept under the hash of its source,
so a changed source is never run with an old library."""
import ctypes
import functools
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

import numpy as np

from od import data
from od.m2 import _per_camera
from od.parallel import DEFAULT_WORKERS

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(__file__).resolve().parent / 'cpp'
BUILDS = ROOT / 'outputs' / 'od-native'


class Bytes(ctypes.Structure):
    _fields_ = [('data', ctypes.POINTER(ctypes.c_uint8)), ('size', ctypes.c_uint64)]


class Observers(ctypes.Structure):
    _fields_ = [('step', ctypes.c_double), ('nodes', ctypes.c_uint64), ('count', ctypes.c_uint64), ('states', ctypes.c_void_p),
                ('number', ctypes.c_void_p), ('satellite', ctypes.c_void_p), ('pos_sigma', ctypes.c_void_p)]


# C functions: result type, argument types. Every module adds its own lines.
DOUBLE, ARRAY, SIZE, INT = ctypes.c_double, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_int
REPORT = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32)
SIGNATURES = {
    'bod_interface': (INT, []),
    'bod_free': (None, [ctypes.POINTER(Bytes)]),
    'bod_last_error': (ctypes.c_char_p, []),
    'bod_multiply_add': (DOUBLE, [DOUBLE, DOUBLE, DOUBLE]),
    'bod_m2_link': (INT, [SIZE, ARRAY, ARRAY, ARRAY, ARRAY, ctypes.POINTER(Observers), ARRAY, ARRAY, ctypes.POINTER(Bytes)]),
    'bod_m3_find_candidates': (INT, [ctypes.c_char_p, SIZE, ctypes.c_int32, ctypes.c_char_p, REPORT, ctypes.c_void_p, ctypes.POINTER(Bytes)]),
}


def source_hash():
    digest = hashlib.sha256()
    for path in sorted(p for p in SOURCE.iterdir() if p.suffix in ('.cpp', '.hpp', '.h', '.txt')):
        text = path.read_bytes().replace(b'\r\n', b'\n')
        digest.update(f'{path.name} {len(text)}\n'.encode() + text)
    return digest.hexdigest()


def find_cmake():
    """The CMake of Visual Studio on Windows, because only that one is sure to know the installed compiler; else that of the PATH."""
    if os.name == 'nt':
        installer = Path(os.environ.get('ProgramFiles(x86)', 'C:/Program Files (x86)')) / 'Microsoft Visual Studio/Installer/vswhere.exe'
        if installer.exists():
            found = subprocess.run([installer, '-latest', '-products', '*', '-property', 'installationPath'], capture_output=True, text=True).stdout.strip()
            cmake = Path(found) / 'Common7/IDE/CommonExtensions/Microsoft/CMake/CMake/bin/cmake.exe'
            if found and cmake.exists():
                return str(cmake)
    cmake = shutil.which('cmake')
    if not cmake:
        raise RuntimeError('the C++ core needs CMake and a C++ compiler (on Windows: Visual Studio Build Tools with C++)')
    return cmake


def build(folder, *options):
    """Compile into `folder`; returns the library. options: more arguments for CMake, for example the Android toolchain."""
    cmake, folder = find_cmake(), Path(folder)
    for command in ([cmake, '-S', SOURCE, '-B', folder, '-DCMAKE_BUILD_TYPE=Release', *options],
                    [cmake, '--build', folder, '--config', 'Release', '--parallel', '2']):
        done = subprocess.run([str(x) for x in command], capture_output=True, text=True, errors='replace', timeout=600)
        if done.returncode:
            raise RuntimeError(f'building the C++ core failed:\n{done.stdout[-3000:]}\n{done.stderr[-3000:]}')
    return next(p for p in (folder / 'Release/bastion_od.dll', folder / 'bastion_od.dll', folder / 'bastion_od.so', folder / 'bastion_od.dylib') if p.exists())


@functools.cache
def library():
    """The loaded library, built first when there is none for this source."""
    path = BUILDS / f'{sys.platform}-{platform.machine().lower()}-{source_hash()[:16]}.lib'
    if not path.exists():
        BUILDS.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='bastion_od_') as tmp:
            part = path.with_suffix(f'.{os.getpid()}')
            shutil.copyfile(build(tmp), part)
        try:
            os.replace(part, path)      # complete or absent, also when two processes build at the same time
        except PermissionError:         # Windows: the other one was first and has already loaded it
            part.unlink()
    return load(path)


def load(path):
    """A library made by build()."""
    lib = ctypes.CDLL(str(path))
    for name, (result, arguments) in SIGNATURES.items():
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    x = 1.0 + 2.0**-30          # x * x needs 61 bits: with one rounding the last one survives
    if lib.bod_multiply_add(x, x, -(1.0 + 2.0**-29)) != 0.0:
        raise RuntimeError('the C++ core was built with fused multiply-add; its results would depend on the processor')
    return lib


def check(code):
    """Raise the error of a C function that did not return 0."""
    if code:
        raise (ValueError if code == 1 else RuntimeError)(library().bod_last_error().decode('utf-8', 'replace'))


def take(result):
    """The content of a result, which is then released."""
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        library().bod_free(ctypes.byref(result))


def _array(values, kind, shape):
    """The values as C sees them; keep the result alive during the call."""
    x = np.ascontiguousarray(values, kind)
    if x.shape != shape:
        raise ValueError(f'expected an array of shape {shape}, got {x.shape}')
    return x


def link(measurements, observers, fps, progress=None, false_per_sr=None, numbers=None):
    """m2.link in C++; returns only the tracklets. numbers: when `observers` holds only some cameras of the network, their numbers;
    the measurements then name a camera by its position."""
    z, n, (nodes, count) = measurements, len(measurements.t), observers.states.shape[:2]
    t, camera, u, sigma = _array(z.t, float, (n,)), _array(z.observer, np.int64, (n,)), _array(z.u, float, (n, 3)), _array(z.sigma, float, (n,))
    states = _array(observers.states, float, (nodes, count, 6))
    number = None if numbers is None else _array(numbers, np.int32, (count,))
    satellite = None if observers.satellite is None else _array(observers.satellite, np.int32, (count,))
    pos_sigma = None if observers.pos_sigma is None else _array(observers.pos_sigma, float, (count,))
    rates = _array(_per_camera(fps, count, 'images per second'), float, (count,))
    density = None if false_per_sr is None else _array(_per_camera(false_per_sr, count, 'false alarms'), float, (count,))
    at = [None if x is None else x.ctypes.data for x in (states, number, satellite, pos_sigma, density)]
    result = Bytes()
    check(library().bod_m2_link(n, t.ctypes.data, camera.ctypes.data, u.ctypes.data, sigma.ctypes.data, Observers(observers.step, nodes, count, *at[:4]),
                                rates.ctypes.data, at[4], result))
    if progress:
        progress(1.0)
    return data.unpack_tracks(take(result))[0]


def find_candidates(tracklets, workers=DEFAULT_WORKERS, progress=None):
    """m3.find_candidates in C++; workers: threads."""
    none = [data.Candidates(float(x.t[0]), np.empty((0, 6)), np.empty((0, 6, 6)), np.empty(0)) for x in tracklets]
    raw, result = data.pack_tracks(tracklets, none, {}), Bytes()
    report = REPORT(lambda _, done, total: progress(done / total)) if progress and len(none) else REPORT()
    check(library().bod_m3_find_candidates(raw, len(raw), workers, None, report, None, result))
    return data.unpack_tracks(take(result))[1]
