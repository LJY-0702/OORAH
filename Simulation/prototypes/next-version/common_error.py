"""THROW-AWAY prototype (draft 09, section 6, check 1): ideal measurements with an error common to each pass, through the present M2 to M5.

    python -B common_error.py <common arcsec> <sigma told to the method, arcsec> <arguments of run_od.py with --noise-arcsec = the independent error>
Both errors are per axis, normal; the common one is one small rotation per pass (one camera, one object, gaps up to 10 s). Truth is read only to make that error.
"""
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from od import data, ideal, orbit  # noqa: E402
from tools import run_od  # noqa: E402

plain = ideal.read_measurements


def with_common(common, told):
    def read(folder, first, end, fps, noise, seed, observers=None):
        z = plain(folder, first, end, fps, noise, seed); who = []
        for path in ideal.measurement_files(folder):
            with np.load(path) as a, np.load(path.with_name(path.name.replace('l1-', 'truth-'))) as b:
                who.append(b['instance_id'][(a['frame'] >= first) & (a['frame'] < end)])
        who = np.concatenate(who); order = np.lexsort((z.t, who, z.observer)); t, o, i = z.t[order], z.observer[order], who[order]
        new = np.r_[True, (np.diff(o) != 0) | (np.diff(i) != 0) | data.new_pass(np.diff(t))]; label = np.empty(len(t), int); label[order] = np.cumsum(new) - 1
        turn = np.random.default_rng([seed, 9]).normal(0, common*orbit.ARCSEC, (label.max() + 1, 3))      # the part along the line of sight does nothing
        u = z.u + np.cross(turn[label], z.u); u /= np.linalg.norm(u, axis=1, keepdims=True)
        print(f'{label.max() + 1} passes, common {common} arcsec, independent {noise}, told {told}', flush=True)
        return z._replace(u=u, sigma=np.full(len(u), told*orbit.ARCSEC)) if hasattr(z, '_replace') else type(z)(z.t, z.observer, u, np.full(len(u), told*orbit.ARCSEC))
    return read


if __name__ == '__main__':
    ideal.read_measurements = with_common(float(sys.argv[1]), float(sys.argv[2]))
    raise SystemExit(run_od.main(sys.argv[3:]))
