"""THROW-AWAY prototype (V3-P2): the world, and measurements with an error common to each pass (from common_error.py at 138fc11, same random numbers)."""
import json
from pathlib import Path
import sys

import numpy as np

SIM = Path(__file__).resolve().parents[2]; sys.path.insert(0, str(SIM))
from od import data, ideal, orbit  # noqa: E402

plain = ideal.read_measurements


def install(common, drift=0.):
    """common: arcsec per axis, one small rotation per pass. drift: arcsec per axis, the change of that rotation from the start to the end of the pass."""
    def read(folder, first, end, fps, noise, seed, observers=None):
        z = plain(folder, first, end, fps, noise, seed); who = []
        for path in ideal.measurement_files(folder):
            with np.load(path) as a, np.load(path.with_name(path.name.replace('l1-', 'truth-'))) as b:
                who.append(b['instance_id'][(a['frame'] >= first) & (a['frame'] < end)])
        who = np.concatenate(who); order = np.lexsort((z.t, who, z.observer)); t, o, i = z.t[order], z.observer[order], who[order]
        new = np.r_[True, (np.diff(o) != 0) | (np.diff(i) != 0) | data.new_pass(np.diff(t))]; label = np.empty(len(t), int); label[order] = np.cumsum(new) - 1; n = label.max() + 1
        rng = np.random.default_rng([seed, 9]); turn = rng.normal(0, common*orbit.ARCSEC, (n, 3))[label]
        if drift:
            a, b = np.full(n, np.inf), np.full(n, -np.inf); np.minimum.at(a, label, z.t); np.maximum.at(b, label, z.t)
            turn += rng.normal(0, drift*orbit.ARCSEC, (n, 3))[label]*((z.t - a[label])/np.maximum(b - a, 1e-3)[label] - .5)[:, None]
        u = z.u + np.cross(turn, z.u); u /= np.linalg.norm(u, axis=1, keepdims=True)
        print(f'{n} passes, common {common}, drift {drift}, independent {noise} arcsec', flush=True)
        return type(z)(z.t, z.observer, u, z.sigma)
    ideal.read_measurements = read


def eligible(truth, seconds):
    needed = json.loads((SIM/'contracts/od-scoring-default.json').read_text(encoding='utf-8'))['min_sightings']
    return {i for i, n in truth.sightings(0, np.rint(seconds*truth.rates)).items() if n >= needed}
