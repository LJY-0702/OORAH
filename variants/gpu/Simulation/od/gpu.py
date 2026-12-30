"""Loads CuPy for the programs that can use a graphics card. The numpy programs stay the reference and the fallback.

CuPy and the CUDA parts it needs live in Simulation/.setup-cache/gpu (not in git, nothing is installed on the computer; only the
driver of the card must be there). Made with:
    python pip.pyz install --only-binary :all: --target Simulation/.setup-cache/gpu/Lib/site-packages "cupy-cuda12x[ctk]==14.3.0"
"""
import functools
import os
from pathlib import Path
import site
import sys

import numpy as np

FOLDER = Path(__file__).resolve().parents[1] / '.setup-cache/gpu'
FLAGS = ('--fmad=false', '-std=c++17')      # as od/cpp: every operation rounds, so sums agree with numpy


@functools.cache
def cupy():
    """The module; RuntimeError with the reason when this computer cannot use it."""
    if (FOLDER / 'Lib/site-packages').is_dir() and str(FOLDER) not in site.PREFIXES:
        site.PREFIXES.append(str(FOLDER))                           # where the CUDA packages look for each other
        sys.path.append(str(FOLDER / 'Lib/site-packages'))          # last: the numpy of the project comes first
        os.environ.setdefault('CUPY_CACHE_DIR', str(FOLDER / 'kernels'))
    try:
        import cupy as cp
        cp.cuda.Device(0).compute_capability
        cp.zeros(1)
    except Exception as error:      # noqa: BLE001  no package, no card, no driver
        raise RuntimeError(f'no GPU: {str(error).strip() or type(error).__name__}') from error
    return cp


def describe():
    """The card and the versions, for the record of a run."""
    cp = cupy(); card = cp.cuda.runtime.getDeviceProperties(0)
    return dict(card=card['name'].decode(), memory_mb=card['totalGlobalMem'] >> 20, cupy=cp.__version__, cuda=cp.cuda.runtime.runtimeGetVersion(), driver=cp.cuda.runtime.driverGetVersion())


@functools.cache
def module(path, defines):
    """A file of kernels, compiled for these constants: ((name, value), ...). Numbers keep all their digits."""
    head = ''.join(f'#define {k} {v!r}\n' if not isinstance(v, float) or v >= 0 else f'#define {k} ({v!r})\n' for k, v in defines)
    return cupy().RawModule(code=head + Path(path).read_text(encoding='utf-8'), options=FLAGS)


def run(kernels, name, count, *args, block=128, each=True):
    """One kernel for `count` threads, or `count` blocks with each=False. int is a 32-bit argument, float a double; anything else as it is."""
    if count:
        kernels.get_function(name)((-(-count // block) if each else count,), (block,), [np.int32(x) if type(x) is int else np.float64(x) if type(x) is float else x for x in args])
