"""Calls the C++ core in od/cpp (M1 to M3 for Windows and Android, M4 and M5 for the laptop). The Python modules stay the reference and the default.

The library is built on first use with CMake and the C++ compiler of the system and kept under the hash of its source,
so a changed source is never run with an old library."""
import ctypes
import functools
import hashlib
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

import numpy as np

from od import data, m4, m5
from od.m2 import _per_camera
from od.parallel import DEFAULT_WORKERS

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(__file__).resolve().parent / 'cpp'
BUILDS = ROOT / 'outputs' / 'od-native'


class Bytes(ctypes.Structure):
    _fields_ = [('data', ctypes.POINTER(ctypes.c_uint8)), ('size', ctypes.c_uint64)]


class Camera(ctypes.Structure):
    _fields_ = [(k, ctypes.c_int32) for k in ('width', 'height')] + [(k, ctypes.c_double) for k in ('fx', 'fy', 'cx', 'cy', 'spot_sigma_px', 'electrons_per_count', 'full_count')]


SPOT = np.dtype([('u', 'f8'), ('v', 'f8'), ('flux', 'f8'), ('peak', 'f8'), ('sigma_px', 'f8'), ('sigma_rad', 'f8'), ('direction', 'f8', 3), ('box', 'i4', 4), ('pixels', 'i4'), ('kind', 'i4')])   # bod_spot


class Observers(ctypes.Structure):
    _fields_ = [('step', ctypes.c_double), ('nodes', ctypes.c_uint64), ('count', ctypes.c_uint64), ('states', ctypes.c_void_p),
                ('number', ctypes.c_void_p), ('satellite', ctypes.c_void_p), ('pos_sigma', ctypes.c_void_p)]


# C functions: result type, argument types. Every module adds its own lines.
DOUBLE, ARRAY, SIZE, INT = ctypes.c_double, ctypes.c_void_p, ctypes.c_uint64, ctypes.c_int
REPORT = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32)
DOUBLES = np.ctypeslib.ndpointer(np.float64, flags='C_CONTIGUOUS')
IMAGE = np.ctypeslib.ndpointer(np.uint16, ndim=2, flags='C_CONTIGUOUS')
POSE = [ctypes.c_void_p, DOUBLE, DOUBLES, ctypes.c_int32, DOUBLES, IMAGE]     # sky, t, attitude, bodies, image
SIGNATURES = {
    'bod_interface': (INT, []),
    'bod_free': (None, [ctypes.POINTER(Bytes)]),
    'bod_last_error': (ctypes.c_char_p, []),
    'bod_multiply_add': (DOUBLE, [DOUBLE, DOUBLE, DOUBLE]),
    'bod_m1_new': (INT, [ctypes.POINTER(Camera), ctypes.POINTER(ctypes.c_void_p)]),
    'bod_m1_free': (None, [ctypes.c_void_p]),
    'bod_m1_search': (INT, [*POSE, ctypes.c_int32, DOUBLES, DOUBLES, ctypes.POINTER(Bytes)]),
    'bod_m1_remember': (INT, POSE),
    'bod_m1_forget': (INT, [ctypes.c_void_p, DOUBLE]),
    'bod_m1_remembered': (ctypes.c_int32, [ctypes.c_void_p, DOUBLES]),
    'bod_m2_link': (INT, [SIZE, ARRAY, ARRAY, ARRAY, ARRAY, ctypes.POINTER(Observers), ARRAY, ARRAY, ctypes.POINTER(Bytes)]),
    'bod_m3_find_candidates': (INT, [ctypes.c_char_p, SIZE, ctypes.c_int32, ctypes.c_char_p, REPORT, ctypes.c_void_p, ctypes.POINTER(Bytes)]),
    'bod_m4_new': (INT, [SIZE, ARRAY, ARRAY, ARRAY, ctypes.POINTER(ctypes.c_void_p)]),
    'bod_m4_free': (None, [ctypes.c_void_p]),
    'bod_m4_starts': (INT, [ctypes.c_void_p, SIZE, SIZE, ARRAY]),
    'bod_m4_reach': (None, [ctypes.c_void_p, SIZE, ARRAY, ARRAY, DOUBLE, ARRAY]),
    'bod_m4_describe': (INT, [ctypes.c_void_p, ctypes.c_int32, REPORT, ctypes.c_void_p, ARRAY]),
    'bod_m4_search': (INT, [ctypes.c_void_p, ARRAY, ctypes.c_int32, REPORT, ctypes.c_void_p, ctypes.POINTER(Bytes)]),
    'bod_m4_score': (INT, [ctypes.c_void_p, SIZE, SIZE, ARRAY, ARRAY, ARRAY, ARRAY, ARRAY, ctypes.c_int32]),
    'bod_m5_fit': (INT, [SIZE, ARRAY, ARRAY, ARRAY, ARRAY, ARRAY, ARRAY, ctypes.c_int32]),
}


def source_hash():
    digest = hashlib.sha256()
    for path in sorted(p for p in SOURCE.iterdir() if p.suffix in ('.cpp', '.hpp', '.h', '.txt')):
        text = path.read_bytes().replace(b'\r\n', b'\n')
        digest.update(f'{path.name} {len(text)}\n'.encode() + text)
    return digest.hexdigest()


def short_reason(note):
    """One line of why the library cannot be used; after a failed build also the first error of the compiler."""
    lines = note.strip().splitlines()
    if len(lines) > 1 and lines[0].endswith(':'):
        lines[0] += ' ' + next((x.strip() for x in lines[1:] if 'error' in x.lower()), lines[1].strip())
    return lines[0]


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


class SkyMemory:
    """star_removal.SkyMemory in C++: the earlier images of one camera. The first image fixes the image size."""

    def __init__(self, optics):
        self.o, self.shape, self.handle = optics, None, None

    def __del__(self):
        if self.handle:
            library().bod_m1_free(self.handle)

    def _pose(self, image, r, t, bodies):
        """The arguments that all calls with an image share."""
        image = np.ascontiguousarray(image)
        if image.ndim != 2 or image.dtype != np.uint16:
            raise ValueError('M1 in C++ takes images of one channel and 16 bits')
        if self.handle is None:
            handle = ctypes.c_void_p(); check(library().bod_m1_new(ctypes.byref(Camera(image.shape[1], image.shape[0], *self.o)), ctypes.byref(handle)))
            self.handle, self.shape = handle, image.shape
        if image.shape != self.shape:
            raise ValueError(f'this camera has images of {self.shape}, got {image.shape}')
        bodies = np.ascontiguousarray(np.zeros((0, 4)) if bodies is None else bodies, np.float64).reshape(-1, 4)
        return self.handle, t, np.ascontiguousarray(r, np.float64).reshape(3, 3), len(bodies), bodies, image

    def add(self, image, r, t, bodies=None):
        """Offer every image; one per second is kept. Call after the image was searched."""
        check(library().bod_m1_remember(*self._pose(image, r, t, bodies)))

    def forget(self, before):
        """Drop images older than this time."""
        if self.handle:
            check(library().bod_m1_forget(self.handle, before))

    @property
    def times(self):
        t = np.zeros(8); return t[:library().bod_m1_remembered(self.handle, t)].tolist() if self.handle else []

    @property
    def bytes(self):
        return len(self.times)*2*math.prod(self.shape or (0,))


def by_both(image, r, t, optics, stars, star_flux, memory, bodies=None):
    """star_removal.by_both() in C++, with its default errors. memory: a SkyMemory of this module with the same optics."""
    if tuple(memory.o) != tuple(optics):
        raise ValueError('the memory belongs to another camera')
    stars = np.ascontiguousarray(stars, np.float64).reshape(-1, 3); star_flux = np.ascontiguousarray(star_flux, np.float64)
    if star_flux.shape != (len(stars),):
        raise ValueError('every star needs one predicted light')
    found = Bytes(); check(library().bod_m1_search(*memory._pose(image, r, t, bodies), len(stars), stars, star_flux, ctypes.byref(found)))
    spots = np.frombuffer(take(found), SPOT); return {k: spots[k] for k in SPOT.names}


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


class _Associate:
    """The heavy steps of M4 in C++, as m4.Steps."""

    def __init__(self, tracks, workers):
        self.n, self.workers, self.handle = len(tracks), workers, ctypes.c_void_p()
        rows = np.array([[T.t, *T.o, *T.vo, *T.l, *T.e1, *T.e2, *T.rate, T.reach, T.smax, T.dof4] for T in tracks], float)
        samples = np.concatenate([np.column_stack([T.dt, 1 / T.sig, T.u, T.pos, T.b1, T.b2]) for T in tracks])
        first = np.cumsum([0] + [len(T.dt) for T in tracks]).astype(np.uint64)
        check(library().bod_m4_new(self.n, rows.ctypes.data, first.ctypes.data, samples.ctypes.data, ctypes.byref(self.handle)))
        for i, T in enumerate(tracks):
            states = np.ascontiguousarray(T.states, float)
            check(library().bod_m4_starts(self.handle, i, len(states), states.ctypes.data))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        library().bod_m4_free(self.handle)

    def describe(self, progress):
        out = np.empty((self.n, 7))
        check(library().bod_m4_describe(self.handle, self.workers, _report(progress), None, out.ctypes.data))
        return out[:, 0], out[:, 1]

    def search(self, rank, progress):
        rank, found = np.ascontiguousarray(rank, np.uint64), Bytes()
        check(library().bod_m4_search(self.handle, rank.ctypes.data, self.workers, _report(progress), None, ctypes.byref(found)))
        rows = np.frombuffer(take(found), float).reshape(-1, 8)
        return rows[:, :2].astype(int), rows[:, 2:]

    def score(self, mem, th, progress=None):
        mem, th = np.ascontiguousarray(mem, np.int64), np.array(th, float, order='C')
        n = len(mem)
        chi2, info, evidence = np.empty(n), np.empty((n, 6, 6)), np.empty(n)
        check(library().bod_m4_score(self.handle, n, mem.shape[1], *[x.ctypes.data for x in (mem, th, chi2, info, evidence)], self.workers if n > 8 else 1))
        return th, chi2, info, evidence


def _report(progress):
    return REPORT(lambda _, done, total: progress(done / total)) if progress else REPORT()


def associate(tracklets, candidates, workers=DEFAULT_WORKERS, progress=None):
    """m4.associate with its heavy steps in C++; workers: threads."""
    return m4.associate_with(_Associate, tracklets, candidates, workers, progress)


def refine(tracklets, groups, workers=DEFAULT_WORKERS, progress=None):
    """m5.refine with its fits in C++; workers: threads."""
    def fit(states, epochs, sightings, _):
        n = len(states)
        samples = np.concatenate([np.column_stack([s.t, s.u, s.sigma, s.pos]) for s in sightings])
        first = np.cumsum([0] + [len(s.t) for s in sightings]).astype(np.uint64)
        epochs, states, chi2, covs = _array(epochs, float, (n,)), np.array(states, float, order='C'), np.empty(n), np.empty((n, 6, 6))
        check(library().bod_m5_fit(n, *[x.ctypes.data for x in (first, samples, epochs, states, chi2, covs)], workers))
        return states, chi2, covs
    return m5.refine_with(fit, tracklets, groups, progress)
