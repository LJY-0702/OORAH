"""M5: final orbit of each group, fitted to all its samples at the middle of the observed time span."""
import math

import numpy as np

from od import orbit
from od.data import need_exact_positions, pack_cov
from od.fit import Sightings, covariance, fit_states

FIT = dict(max_iter=40, damping=1e-2, min_damping=1e-12)


def refine(tracklets, groups, progress=None):
    """Catalogue orbits, one dict per group in the same order (fields: 02). A group without a fit has null values."""
    return refine_with(_fit, tracklets, groups, progress)


def refine_with(fit, tracklets, groups, progress):
    """refine with another program for the fits; arguments and results as _fit."""
    need_exact_positions(tracklets)
    orbits, known, several = [], [], []
    for group in groups:
        members = [tracklets[i] for i in group.tracklets]
        first, last = min(x.t_start for x in members), max(x.t_end for x in members)
        orbits.append(dict(tracklets=[int(i) for i in group.tracklets], observers=sorted({x.observer for x in members}),
                           t_first_s=first, t_last_s=last, t_epoch_s=0.5 * (first + last),
                           state=None, cov_upper=None, chi2=None, dof=None, hyperbolic=None))
        if group.fit is not None:
            known.append((orbits[-1], members, group.fit))
            several.append(len(members) > 1)
    if not known:
        return orbits
    epoch, start = np.array([entry['t_epoch_s'] for entry, _, _ in known]), np.array([x.state for _, _, x in known])
    r, v, phi = orbit.propagate(start[:, :3], start[:, 3:], epoch - [x.t_epoch for _, _, x in known], stm=True)
    # The candidate orbit of a lone tracklet already is the fit to all its samples: only move it.
    state, chi2 = np.hstack([r, v]), np.array([x.chi2 for _, _, x in known])
    cov = phi @ np.array([x.cov for _, _, x in known]) @ phi.transpose(0, 2, 1)
    joined = np.flatnonzero(several)
    if len(joined):
        state[joined], chi2[joined], cov[joined] = fit(state[joined], epoch[joined], [Sightings.of(known[i][1]) for i in joined], progress)
    unbound = orbit.energy(state[:, :3], state[:, 3:]) >= 0.0
    for (entry, members, _), x, c, P, h in zip(known, state, chi2, cov, unbound):
        entry.update(state=x.tolist(), cov_upper=pack_cov(P).tolist(), chi2=float(c) if math.isfinite(c) else None,
                     dof=max(1, 2 * sum(len(m.t) for m in members) - 6), hyperbolic=bool(h))
    if progress:
        progress(1.0)
    return orbits


def _fit(states, epochs, sightings, progress):
    """Orbits fitted to their sightings from the given states (K, 6) at the epochs: states, chi2 (K,), covariances (K, 6, 6)."""
    states, chi2, covs = states.copy(), np.empty(len(states)), np.empty((len(states), 6, 6))
    for i, s in enumerate(sightings):
        x, c, info = fit_states(states[i][None], epochs[i], s, polish=True, **FIT)
        states[i], chi2[i], covs[i] = x[0], c[0], covariance(info[0])
        if progress:
            progress((i + 1) / len(states))
    return states, chi2, covs
