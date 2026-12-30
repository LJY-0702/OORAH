"""Input from the simulator's ideal measurement layer (02 section 5): angles of every detection, observer states.

Reads only observer, frame and angles of l1-*.npz, and only the observer columns of trajectory.bin.
"""
import json
from pathlib import Path

import numpy as np

from blocks.ideal_geometry import camera_rates
from blocks.trajectory_reader import TrajectoryReader
from od import orbit
from od.data import Measurements, ObserverStates

NOISE_FREE_SIGMA = 0.01     # arcsec, assumed error of angles without added noise


def read_scenario(path):
    """Images per second (one number, or one for each camera when they differ), number of objects (only to skip their columns in
    trajectory.bin) and number of observers."""
    scenario = json.loads(Path(path).read_text(encoding='utf-8'))
    rates = camera_rates(scenario).astype(float)
    return rates if len(set(rates.tolist())) > 1 else float(rates[0]), len(scenario['objects']), len(scenario['observers'])


def read_satellites(path):
    """For each camera the number of its satellite: that of the first camera on it. Without satellite_id the name of the
    satellite is the observer_id, as in contracts/validate.py."""
    first, observers = {}, json.loads(Path(path).read_text(encoding='utf-8'))['observers']
    return np.array([first.setdefault(o.get('satellite_id', o.get('observer_id', k)), k) for k, o in enumerate(observers)])


def read_observers(trajectory, n_objects, n_observers, t_end, satellite=None):
    """Observer states from t = 0 to t_end (s); satellite: from read_satellites()."""
    reader = TrajectoryReader(trajectory)
    try:
        nodes = int(np.ceil(t_end / reader.step)) + 2
        return ObserverStates(reader.step, np.array(reader.states[:nodes, n_objects:n_objects + n_observers]), satellite)
    finally:
        reader.close()


def measurement_files(folder):
    files = sorted(Path(folder).glob('l1-*.npz'))
    if not files:
        raise FileNotFoundError(f'no l1-*.npz in {folder}')
    return files


def read_measurements(folder, first_frame, end_frame, fps, noise_arcsec, seed, observers=None):
    """Detections with first_frame <= frame < end_frame, with normal noise added on both tangent axes.

    A frame number counts the images of its own camera; first_frame, end_frame and fps are one number or one for each camera.

    noise_arcsec: one number, or one for each camera. The noise of a detection depends on the seed and the frames chosen, not on `observers` (None = all)."""
    parts = []
    for path in measurement_files(folder):
        with np.load(path) as z:
            frame = z['frame']
            first, end = (x if np.ndim(x) == 0 else x[z['observer']] for x in (first_frame, end_frame))
            keep = np.flatnonzero((frame >= first) & (frame < end))
            parts.append((frame[keep].astype(np.int64), z['observer'][keep].astype(np.int64), z['ra_rad'][keep], z['dec_rad'][keep]))
    frame, observer, ra, dec = map(np.concatenate, zip(*parts))
    u = orbit.direction(ra, dec)
    noise = np.asarray(noise_arcsec, float)
    if noise.ndim:
        noise = noise[observer][:, None]
    sigma = np.where(noise > 0, noise, NOISE_FREE_SIGMA) * orbit.ARCSEC
    if (noise > 0).any():
        rng = np.random.default_rng(seed)
        e1, e2 = orbit.tangent_basis(u)
        n1, n2 = (rng.normal(0.0, np.where(noise > 0, sigma, 0.0), size=(len(u), 1)) for _ in range(2))
        u = u + n1 * e1 + n2 * e2
        u /= np.linalg.norm(u, axis=1, keepdims=True)
    keep = np.full(len(u), True) if observers is None else np.isin(observer, observers)
    return Measurements(frame[keep] * (1.0 / (fps if np.ndim(fps) == 0 else fps[observer[keep]])), observer[keep], u[keep], np.broadcast_to(sigma, (len(u), 1))[keep, 0].copy())
