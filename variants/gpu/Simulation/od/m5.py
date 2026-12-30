"""M5: final orbit of each group, fitted to all its samples at the middle of the observed time span."""
import math

import numpy as np

from od import orbit
from od.data import need_exact_positions, pack_cov
from od.fit import Sightings, covariance, fit_states
from od.parallel import pool_map


def refine(tracklets, groups, progress=None, workers=1):
    """Catalogue orbits, one dict per group in the same order (fields: 02). A group without a fit has null values.
    workers: processes; every group is fitted by itself."""
    need_exact_positions(tracklets)
    orbits, jobs = [], []
    for group in groups:
        members = [tracklets[i] for i in group.tracklets]
        first, last = min(x.t_start for x in members), max(x.t_end for x in members)
        entry = dict(tracklets=[int(i) for i in group.tracklets], observers=sorted({x.observer for x in members}),
                     t_first_s=first, t_last_s=last, t_epoch_s=0.5 * (first + last),
                     state=None, cov_upper=None, chi2=None, dof=None, hyperbolic=None)
        if group.fit is not None:
            jobs.append((len(orbits), (members, group.fit, entry['t_epoch_s'])))
        orbits.append(entry)
    with pool_map(min(workers, len(jobs) // 8 + 1)) as run:
        for (i, _), fields in zip(jobs, run(_orbit, [x for _, x in jobs], progress, chunk=8)):
            orbits[i].update(fields)
    return orbits


def _orbit(job):
    members, start, epoch = job
    r, v, phi = orbit.propagate(start.state[:3], start.state[3:], epoch - start.t_epoch, stm=True)
    x = np.concatenate([r[0], v[0]])
    if len(members) > 1:
        states, chi2, info = fit_states(x[None], epoch, Sightings.of(members), max_iter=40, damping=1e-2, min_damping=1e-12)
        x, chi2, cov = states[0], float(chi2[0]), covariance(info[0])
    else:       # the candidate orbit already is the fit to all samples
        chi2, cov = start.chi2, phi[0] @ start.cov @ phi[0].T
    return dict(state=x.tolist(), cov_upper=pack_cov(cov).tolist(), chi2=float(chi2) if math.isfinite(chi2) else None,
                dof=max(1, 2 * sum(len(m.t) for m in members) - 6), hyperbolic=bool(orbit.energy(x[None, :3], x[None, 3:])[0] >= 0.0))
