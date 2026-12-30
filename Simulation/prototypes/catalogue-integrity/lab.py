"""THROW-AWAY prototype: the full comparison of the protections, unattended, for the lab PC. Run again to continue.

    python -B Simulation/prototypes/catalogue-integrity/lab.py           (from the root of a clean clone, on Windows)
Development world 1 is built as in long-lookback/lab.py (world()). 4 variants x (clean; 15 arcsec common error per pass, model none and pass) x 2, 5 and 10 observers chosen by viewing geometry
(long-lookback/cameras.py), 24 h,
at most 4 runs at a time, below-normal priority. A run whose log has its RESULT line is skipped.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
SIM = HERE.parents[1]
sys.path.insert(0, str(HERE.parent/'long-lookback'))
import importlib.util  # noqa: E402
import numpy as np  # noqa: E402
import cameras  # noqa: E402
spec = importlib.util.spec_from_file_location('lookback_lab', HERE.parent/'long-lookback/lab.py'); shared = importlib.util.module_from_spec(spec); spec.loader.exec_module(shared)


def main():
    out = SIM/'outputs/integrity-lab'; out.mkdir(parents=True, exist_ok=True); npz = shared.world(out)
    with np.load(npz) as f:
        z = {k: f[k] for k in ('t', 'camera', 'who', 'cameras')}
    groups = {str(n): ','.join(map(str, cameras.chosen(z, n))) for n in (2, 5, 10)}; print('observers chosen by viewing geometry', groups, flush=True)
    jobs = [(v, e, n) for n in groups for e in ('clean', 'none15', 'pass15') for v in ('base', 'margin', 'hold', 'recheck')]
    extra = dict(clean=[], none15=['--common', '15', '--model', 'none'], pass15=['--common', '15', '--model', 'pass'])

    def result(log):
        return next((x[7:] for x in log.read_text(encoding='utf-8').splitlines() if x.startswith('RESULT ')), None) if log.exists() else None

    def one(job):
        v, e, n = job; name = f'{v}-{e}-cameras-{n}'; log = out/f'{name}.log'
        if not result(log):
            print('start', name, flush=True)
            code = shared.run([HERE/'integrity.py', npz, n, out/name, '--variant', v, *extra[e], '--observers', groups[n], '--hours', '24', '--pool', '24', '--every', '2', '--late', '3', '--workers', '1'], log)
            print('end', name, 'exit', code, flush=True)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(one, jobs))
    lines = [f'{v}-{e}-cameras-{n}: {result(out/f"{v}-{e}-cameras-{n}.log") or "NOT FINISHED"}' for v, e, n in jobs]
    (out/'summary.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8'); print('\n'.join(lines))


if __name__ == '__main__':
    main()
