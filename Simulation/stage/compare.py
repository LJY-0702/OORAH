"""Two results of the same input: phone against laptop, and this run against a rehearsal (rule: 02 section 5)."""
from collections import Counter
import json
import math
from pathlib import Path

import numpy as np

from od import data, orbit
from od.fit import Sightings, covariance, residuals

CONFIG_SCHEMA = 'bastion.stage-config/1'
LABELS = dict(time_s='觀測時間', direction_arcsec='觀測方向', sigma_relative='觀測誤差', observer_position_m='觀測者位置', observer_velocity_m_s='觀測者速度',
              candidate_chi2='候選軌道', candidate_best_chi2='候選軌道', candidate_sigma_ratio='候選軌道的誤差範圍', candidate_missing='候選軌道')
CANDIDATE = [name for name in LABELS if name.startswith('candidate_')]
FITS = 100              # chi2 per degree of freedom up to which an orbit explains the samples: errors ten times as large as stated. Measured: 0.6 to 1.3, or above 1e5
SIGHTED_TWICE = 2       # states are compared only for orbits from at least two tracklets


def _keys(tracklets):
    """A name for each tracklet that does not depend on its place in the file."""
    seen, keys = Counter(), []
    for i in data.canonical_order(tracklets):
        base = (tracklets[i].observer, tracklets[i].t_start, tracklets[i].t_end)
        keys.append((i, (*base, seen[base])))
        seen[base] += 1
    return dict(keys)


def load_tolerance(path):
    """The limits of compare_tracks from a stage configuration (contracts/stage-default.json)."""
    config = json.loads(Path(path).read_text(encoding='utf-8'))
    limits = config.get('phone_tolerance') if config.get('schema') == CONFIG_SCHEMA else None
    if not isinstance(limits, dict) or limits.keys() != LABELS.keys() or not all(
            type(x) in (int, float) and (x > 0 or x == 0 and name == 'candidate_missing') for name, x in limits.items()):
        raise ValueError(f'{path}：需要 {CONFIG_SCHEMA}，phone_tolerance 要有 {"、".join(LABELS)}，都大於 0（candidate_missing 可以是 0）')
    return limits


def _freedom(x):
    return max(1, 2 * len(x.t) - 6)


def _candidates(x, c, own_x, own_c):
    """How far the phone's candidates are from being right for our own samples of the tracklet.

    States are not compared one by one: rounding in the last digit changes how many candidates M3 keeps, and moves poorly
    determined ones by thousands of km. Any good candidate must still fit the samples as well as it says."""
    if not len(c.chi2):
        return dict(candidate_chi2=0.0, candidate_best_chi2=0.0, candidate_sigma_ratio=1.0, candidate_missing=int(len(own_c.chi2) > 0))
    try:
        with np.errstate(all='ignore'):
            chi2, _, jac = residuals(c.states, own_c.t_ref, Sightings.of([own_x]))
            own = np.array([np.diag(covariance(j.T @ j)) for j in jac])
            ratio = np.sqrt(np.diagonal(c.covs, axis1=1, axis2=2) / own)
            ratio = np.maximum(ratio, 1 / ratio).max()
            sd = np.sqrt(np.diagonal(c.covs, axis1=1, axis2=2))
            if not (np.abs(c.covs) <= 1.000001 * sd[:, :, None] * sd[:, None, :]).all():        # no covariance has such numbers; M4 would stop at them
                ratio = math.inf
    except (ArithmeticError, ValueError, np.linalg.LinAlgError):
        return dict(candidate_chi2=math.inf, candidate_best_chi2=math.inf, candidate_sigma_ratio=math.inf, candidate_missing=0)
    # an orbit that fits s times worse than the errors explain has a chi2 that is also s times as sensitive to the last digits
    best = own_c.chi2[0] if len(own_c.chi2) else c.chi2[0]
    excess = max(1.0, best / _freedom(own_x))
    return dict(candidate_chi2=np.abs(chi2 - c.chi2).max(), candidate_best_chi2=max(0.0, c.chi2[0] - best) / excess, candidate_sigma_ratio=ratio, candidate_missing=0)


def _more(name, so_far, value):
    return so_far + value if name == 'candidate_missing' else max(so_far, value)


def compare_tracks(path_phone, path_own, tolerance):
    """dict(tracklets, judged, problem, largest, other_count, unfit): what makes the phone's file differ from our own copy, for the page, or None;
    the largest difference per entry of the tolerance (candidate_missing: how many tracklets lost every orbit); tracklets with another
    number of candidates (allowed); and the same differences of the tracklets that none of our own orbits fits, with how many of them
    only the phone has orbits for. judged: tracklets whose candidates counted, the others.

    The candidates of those are recorded, not judged: which of the wrong orbits M3 ends with depends on the last bit of the input.
    M4 and M5 decide what becomes of them. Numbers that are not finite are refused everywhere."""
    (tp, cp, _), (to, co, _) = data.read_tracks(path_phone), data.read_tracks(path_own)
    out = dict(tracklets=len(tp), judged=0, problem=None, largest={}, other_count=0, unfit=dict(tracklets=0, only_phone=0, largest={}))
    if len(tp) != len(to):
        return dict(out, problem=f'手機找到 {len(tp)} 段短軌跡，筆電找到 {len(to)} 段')
    largest, unfit = dict.fromkeys(LABELS, 0.0), dict.fromkeys(CANDIDATE, 0.0)
    for i, k in zip(data.canonical_order(tp), data.canonical_order(to)):
        x, y, c, d = tp[i], to[k], cp[i], co[k]
        if (x.observer, x.satellite, x.n_detections, len(x.t)) != (y.observer, y.satellite, y.n_detections, len(y.t)) or not np.array_equal(x.pos_sigma, y.pos_sigma):
            return dict(out, problem='手機找到的短軌跡和筆電不同')
        off = dict(
            time_s=max(np.abs(x.t - y.t).max(), abs(x.t_start - y.t_start), abs(x.t_end - y.t_end), abs(c.t_ref - d.t_ref)),
            direction_arcsec=np.linalg.norm(x.u - y.u, axis=1).max() / orbit.ARCSEC, sigma_relative=np.abs(x.sigma / y.sigma - 1).max(),
            observer_position_m=np.linalg.norm(x.pos - y.pos, axis=1).max(), observer_velocity_m_s=np.linalg.norm(x.vel - y.vel, axis=1).max(),
            **_candidates(x, c, y, d))
        out['other_count'] += len(c.chi2) != len(d.chi2)
        off = {name: float(v) if np.isfinite(v) else math.inf for name, v in off.items()}
        if not (len(d.chi2) and d.chi2[0] <= FITS * _freedom(y)) and all(math.isfinite(off[name]) for name in CANDIDATE):
            out['unfit']['tracklets'] += 1
            out['unfit']['only_phone'] += len(c.chi2) > 0 == len(d.chi2)
            unfit = {name: _more(name, unfit[name], off.pop(name)) for name in CANDIDATE}
        else:
            out['judged'] += 1
        largest = {name: _more(name, largest[name], v) for name, v in dict(dict.fromkeys(LABELS, 0.0), **off).items()}
    wrong = [LABELS[name] for name in LABELS if largest[name] > tolerance[name]]
    out['unfit']['largest'] = unfit
    out['largest'] = {name: v if math.isfinite(v) else None for name, v in largest.items()}
    if not wrong:
        return out
    if largest['candidate_missing'] > tolerance['candidate_missing'] and len(wrong) == 1:
        return dict(out, problem=f'有 {largest["candidate_missing"]:.0f} 段短軌跡，筆電有候選軌道、手機沒有')
    return dict(out, problem=f'手機的{wrong[0]}和筆電算的不同')


def compare_runs(folder_a, folder_b):
    """dict(orbits, only_here, only_there, position_m): groups of tracklets that only run a or only run b has; the largest
    distance between equal groups of at least two tracklets."""
    def load(folder):
        catalogue = data.read_catalogue(folder / 'catalogue.json')
        keys = _keys(data.read_tracks(folder / catalogue['tracks']['file'])[0])
        return {frozenset(keys[i] for i in o['tracklets']): o for o in catalogue['orbits']}
    a, b = load(folder_a), load(folder_b)
    off = [float(np.linalg.norm(np.subtract(a[k]['state'][:3], b[k]['state'][:3]))) for k in a.keys() & b.keys()
           if len(k) >= SIGHTED_TWICE and a[k]['state'] and b[k]['state']]
    return dict(orbits=len(a), only_here=len(a.keys() - b.keys()), only_there=len(b.keys() - a.keys()), position_m=max(off, default=None))
