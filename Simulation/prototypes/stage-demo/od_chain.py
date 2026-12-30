"""Throwaway M2 -> M3 -> M4 -> M5 angle-only orbit determination feasibility prototype.

Hard boundary:
  - Chain functions (M2, M3, M4, M5) receive only L1 angles and observer states.
  - Truth files and object states are accessed ONLY inside evaluate(), called after
    the chain has completed and written its intermediate result to disk.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")  # one thread per worker process
import numpy as np

_SIM_DIR = Path(__file__).resolve().parents[2]
if str(_SIM_DIR) not in sys.path:
    sys.path.insert(0, str(_SIM_DIR))

# Note: adapter.trajectory imports GMAT/jplephem at module level, which are absent
# in agent-python; TrajectoryReader reads the exact same BSTTRJ02 memmap & Hermite
# polynomials without GMAT/jplephem dependencies.
from blocks.trajectory_reader import TrajectoryReader

MU_EARTH = 398600441800000.0
R_EARTH_M = 6378137.0
MIN_PERIGEE_M = 6378000.0 + 100000.0
ARCSEC_TO_RAD = math.pi / (180.0 * 3600.0)
RAD_TO_ARCSEC = 1.0 / ARCSEC_TO_RAD
RAD_TO_DEG = 180.0 / math.pi

DEFAULT_IDEAL_DIR = _SIM_DIR / "outputs" / "proto-ideal-6h" / "ideal"
DEFAULT_SCENARIO = _SIM_DIR / "outputs" / "population-five-day-autonomous-v5-20261015" / "scenario.json"
DEFAULT_TRAJECTORY = _SIM_DIR / "outputs" / "population-five-day-autonomous-v5-20261015" / "native" / "trajectory.bin"
DEFAULT_OUTPUT_DIR = _SIM_DIR / "outputs" / "proto-od"


def _format_noise_tag(noise_arcsec: float) -> str:
    if float(noise_arcsec) == int(noise_arcsec):
        return str(int(noise_arcsec))
    return f"{noise_arcsec:g}"


def _orthonormal_tangent_basis(u: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return (e1, e2) unit vectors perpendicular to unit vectors u (..., 3)."""
    ref = np.zeros_like(u)
    near_pole = np.abs(u[..., 2]) >= 0.9
    ref[~near_pole, 2] = 1.0
    ref[near_pole, 0] = 1.0
    e1 = np.cross(ref, u)
    e1 /= np.linalg.norm(e1, axis=-1, keepdims=True)
    e2 = np.cross(u, e1)
    e2 /= np.linalg.norm(e2, axis=-1, keepdims=True)
    return e1, e2


def _radec_to_unit(ra_rad: np.ndarray, dec_rad: np.ndarray) -> np.ndarray:
    cos_dec = np.cos(dec_rad)
    return np.stack([cos_dec * np.cos(ra_rad), cos_dec * np.sin(ra_rad), np.sin(dec_rad)], axis=-1)


def _unit_to_radec(u: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    ra = np.mod(np.arctan2(u[..., 1], u[..., 0]), math.tau)
    dec = np.arcsin(np.clip(u[..., 2], -1.0, 1.0))
    return ra, dec


def _angle_between_units(u1: np.ndarray, u2: np.ndarray) -> np.ndarray:
    diff = np.linalg.norm(u1 - u2, axis=-1)
    return 2.0 * np.arcsin(np.clip(0.5 * diff, 0.0, 1.0))


# =============================================================================
# Vectorized Universal-Variable Two-Body Propagator + Analytic STM
# =============================================================================

def _stumpff_2345(z: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    c2 = np.empty_like(z)
    c3 = np.empty_like(z)
    c4 = np.empty_like(z)
    c5 = np.empty_like(z)
    small = np.abs(z) <= 0.1
    pos = (~small) & (z > 0.0)
    neg = (~small) & (z < 0.0)
    if np.any(small):
        zs = z[small]
        c2[small] = 0.5 - zs / 24.0 + zs**2 / 720.0 - zs**3 / 40320.0 + zs**4 / 3628800.0 - zs**5 / 479001600.0
        c3[small] = 1.0 / 6.0 - zs / 120.0 + zs**2 / 5040.0 - zs**3 / 362880.0 + zs**4 / 39916800.0 - zs**5 / 6227020800.0
        c4[small] = 1.0 / 24.0 - zs / 720.0 + zs**2 / 40320.0 - zs**3 / 3628800.0 + zs**4 / 479001600.0 - zs**5 / 87178291200.0
        c5[small] = 1.0 / 120.0 - zs / 5040.0 + zs**2 / 362880.0 - zs**3 / 39916800.0 + zs**4 / 6227020800.0 - zs**5 / 1307674368000.0
    if np.any(pos):
        zp = z[pos]
        s = np.sqrt(zp)
        c2p = (1.0 - np.cos(s)) / zp
        c3p = (s - np.sin(s)) / (zp * s)
        c2[pos] = c2p
        c3[pos] = c3p
        c4[pos] = (0.5 - c2p) / zp
        c5[pos] = (1.0 / 6.0 - c3p) / zp
    if np.any(neg):
        zn = z[neg]
        s = np.minimum(np.sqrt(-zn), 100.0)
        c2n = (np.cosh(s) - 1.0) / (-zn)
        c3n = (np.sinh(s) - s) / ((-zn) * s)
        c2[neg] = c2n
        c3[neg] = c3n
        c4[neg] = (0.5 - c2n) / zn
        c5[neg] = (1.0 / 6.0 - c3n) / zn
    return c2, c3, c4, c5


def _stumpff_23(z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    c2 = np.empty_like(z)
    c3 = np.empty_like(z)
    small = np.abs(z) <= 0.1
    pos = (~small) & (z > 0.0)
    neg = (~small) & (z < 0.0)
    if np.any(small):
        zs = z[small]
        c2[small] = 0.5 - zs / 24.0 + zs**2 / 720.0 - zs**3 / 40320.0 + zs**4 / 3628800.0 - zs**5 / 479001600.0
        c3[small] = 1.0 / 6.0 - zs / 120.0 + zs**2 / 5040.0 - zs**3 / 362880.0 + zs**4 / 39916800.0 - zs**5 / 6227020800.0
    if np.any(pos):
        zp = z[pos]
        s = np.sqrt(zp)
        c2[pos] = (1.0 - np.cos(s)) / zp
        c3[pos] = (s - np.sin(s)) / (zp * s)
    if np.any(neg):
        zn = z[neg]
        s = np.minimum(np.sqrt(-zn), 100.0)
        c2[neg] = (np.cosh(s) - 1.0) / (-zn)
        c3[neg] = (np.sinh(s) - s) / ((-zn) * s)
    return c2, c3


def propagate_two_body(
    r0: np.ndarray,
    v0: np.ndarray,
    dt: np.ndarray | float,
    mu: float = MU_EARTH,
    compute_stm: bool = False,
) -> tuple[np.ndarray, np.ndarray, np.ndarray | None]:
    """Vectorized universal-variable two-body propagation with optional 6x6 STM.

    r0, v0: shape (N, 3) or (3,).
    dt: shape (N,) or scalar.
    Returns (r1, v1, Phi_or_None) with shapes (N, 3), (N, 3), (N, 6, 6).
    """
    r0_arr = np.atleast_2d(np.asarray(r0, dtype=np.float64))
    v0_arr = np.atleast_2d(np.asarray(v0, dtype=np.float64))
    n = r0_arr.shape[0]
    dt_arr = np.broadcast_to(np.asarray(dt, dtype=np.float64), (n,)).copy()
    if n == 0:
        phi = np.empty((0, 6, 6), dtype=np.float64) if compute_stm else None
        return np.empty((0, 3), dtype=np.float64), np.empty((0, 3), dtype=np.float64), phi

    sq_mu = math.sqrt(mu)
    r0n = np.linalg.norm(r0_arr, axis=1)
    v02 = np.sum(v0_arr * v0_arr, axis=1)
    sigma0 = np.sum(r0_arr * v0_arr, axis=1) / sq_mu
    alpha = 2.0 / r0n - v02 / mu

    chi = np.where(alpha > 1e-12, sq_mu * alpha * dt_arr, sq_mu * dt_arr / r0n)
    chi = np.where(dt_arr == 0.0, 0.0, chi)

    nonzero = dt_arr != 0.0
    if np.any(nonzero):
        base_bound = np.maximum(np.abs(chi) * 4.0, sq_mu * np.abs(dt_arr) / r0n * 4.0 + 1.0)
        lo = np.where(dt_arr >= 0.0, 0.0, -base_bound)
        hi = np.where(dt_arr >= 0.0, base_bound, 0.0)

        def _eval_F(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
            z_ = alpha * x * x
            c2_, c3_ = _stumpff_23(z_)
            u0_ = 1.0 - z_ * c2_
            u1_ = x * (1.0 - z_ * c3_)
            u2_ = x * x * c2_
            u3_ = x * x * x * c3_
            F_ = r0n * u1_ + sigma0 * u2_ + u3_ - sq_mu * dt_arr
            dF_ = r0n * u0_ + sigma0 * u1_ + u2_
            return F_, dF_

        for _ in range(25):
            Fhi, _ = _eval_F(hi)
            need = nonzero & (dt_arr > 0.0) & (Fhi < 0.0)
            if not np.any(need):
                break
            hi = np.where(need, hi * 2.0 + 1.0, hi)

        for _ in range(25):
            Flo, _ = _eval_F(lo)
            need = nonzero & (dt_arr < 0.0) & (Flo > 0.0)
            if not np.any(need):
                break
            lo = np.where(need, lo * 2.0 - 1.0, lo)

        chi = np.clip(chi, lo, hi)
        active = nonzero.copy()
        for _ in range(45):
            F, dF = _eval_F(chi)
            hi = np.where(active & (F > 0.0), chi, hi)
            lo = np.where(active & (F <= 0.0), chi, lo)
            step = np.divide(F, dF, out=np.zeros_like(F), where=dF > 0.0)
            new_chi = chi - step
            bad = (new_chi <= lo) | (new_chi >= hi) | (~np.isfinite(new_chi))
            new_chi = np.where(bad, 0.5 * (lo + hi), new_chi)
            done = (~active) | (np.abs(new_chi - chi) <= 1e-13 * np.maximum(1.0, np.abs(new_chi))) | (
                (hi - lo) <= 1e-13 * np.maximum(1.0, np.abs(new_chi))
            )
            chi = np.where(active, new_chi, chi)
            active = ~done
            if not np.any(active):
                break

    z = alpha * chi * chi
    if compute_stm:
        c2, c3, c4, c5 = _stumpff_2345(z)
    else:
        c2, c3 = _stumpff_23(z)

    u0 = 1.0 - z * c2
    u1 = chi * (1.0 - z * c3)
    u2 = chi * chi * c2
    u3 = chi * chi * chi * c3

    f = 1.0 - u2 / r0n
    g = (r0n * u1 + sigma0 * u2) / sq_mu
    r1 = f[:, None] * r0_arr + g[:, None] * v0_arr
    r1n = np.linalg.norm(r1, axis=1)
    fd = -sq_mu / (r1n * r0n) * u1
    gd = 1.0 - u2 / r1n
    v1 = fd[:, None] * r0_arr + gd[:, None] * v0_arr

    if not compute_stm:
        return r1, v1, None

    u4 = chi**4 * c4
    u5 = chi**5 * c5

    dF_dalpha = 0.5 * (r0n * (u3 - chi * u2) + sigma0 * (2.0 * u4 - chi * u3) + (3.0 * u5 - chi * u4))
    r0hat = r0_arr / r0n[:, None]
    dalpha_dr0 = -2.0 * r0_arr / (r0n[:, None] ** 3)
    dalpha_dv0 = -2.0 * v0_arr / mu

    dchi_dr0 = -(u1[:, None] * r0hat + u2[:, None] * (v0_arr / sq_mu) + dF_dalpha[:, None] * dalpha_dr0) / r1n[:, None]
    dchi_dv0 = -(u2[:, None] * (r0_arr / sq_mu) + dF_dalpha[:, None] * dalpha_dv0) / r1n[:, None]

    du2_da = 0.5 * (2.0 * u4 - chi * u3)
    du1_da = 0.5 * (u3 - chi * u2)

    du2_dr0 = u1[:, None] * dchi_dr0 + du2_da[:, None] * dalpha_dr0
    du2_dv0 = u1[:, None] * dchi_dv0 + du2_da[:, None] * dalpha_dv0
    du1_dr0 = u0[:, None] * dchi_dr0 + du1_da[:, None] * dalpha_dr0
    du1_dv0 = u0[:, None] * dchi_dv0 + du1_da[:, None] * dalpha_dv0

    df_dr0 = -du2_dr0 / r0n[:, None] + (u2 / r0n**2)[:, None] * r0hat
    df_dv0 = -du2_dv0 / r0n[:, None]

    dg_dr0 = (u1[:, None] * r0hat + r0n[:, None] * du1_dr0 + (v0_arr / sq_mu) * u2[:, None] + sigma0[:, None] * du2_dr0) / sq_mu
    dg_dv0 = (r0n[:, None] * du1_dv0 + (r0_arr / sq_mu) * u2[:, None] + sigma0[:, None] * du2_dv0) / sq_mu

    I3 = np.eye(3)[None, :, :]
    Phi_rr = f[:, None, None] * I3 + r0_arr[:, :, None] * df_dr0[:, None, :] + v0_arr[:, :, None] * dg_dr0[:, None, :]
    Phi_rv = g[:, None, None] * I3 + r0_arr[:, :, None] * df_dv0[:, None, :] + v0_arr[:, :, None] * dg_dv0[:, None, :]

    r1hat = r1 / r1n[:, None]
    dr1n_dr0 = np.einsum("ni,nij->nj", r1hat, Phi_rr)
    dr1n_dv0 = np.einsum("ni,nij->nj", r1hat, Phi_rv)

    u1_r1r0 = u1 / (r1n * r0n)
    dfd_dr0 = -sq_mu * (du1_dr0 / (r1n * r0n)[:, None] - (u1_r1r0 / r1n)[:, None] * dr1n_dr0 - (u1_r1r0 / r0n)[:, None] * r0hat)
    dfd_dv0 = -sq_mu * (du1_dv0 / (r1n * r0n)[:, None] - (u1_r1r0 / r1n)[:, None] * dr1n_dv0)

    u2_r1 = u2 / r1n
    dgd_dr0 = -du2_dr0 / r1n[:, None] + (u2_r1 / r1n)[:, None] * dr1n_dr0
    dgd_dv0 = -du2_dv0 / r1n[:, None] + (u2_r1 / r1n)[:, None] * dr1n_dv0

    Phi_vr = fd[:, None, None] * I3 + r0_arr[:, :, None] * dfd_dr0[:, None, :] + v0_arr[:, :, None] * dgd_dr0[:, None, :]
    Phi_vv = gd[:, None, None] * I3 + r0_arr[:, :, None] * dfd_dv0[:, None, :] + v0_arr[:, :, None] * dgd_dv0[:, None, :]

    Phi = np.empty((n, 6, 6), dtype=np.float64)
    Phi[:, :3, :3] = Phi_rr
    Phi[:, :3, 3:] = Phi_rv
    Phi[:, 3:, :3] = Phi_vr
    Phi[:, 3:, 3:] = Phi_vv
    return r1, v1, Phi


def orbital_elements(r: np.ndarray, v: np.ndarray, mu: float = MU_EARTH) -> dict[str, np.ndarray]:
    """Vectorized osculating orbital elements from (N, 3) position & velocity."""
    r = np.atleast_2d(np.asarray(r, dtype=np.float64))
    v = np.atleast_2d(np.asarray(v, dtype=np.float64))
    rn = np.linalg.norm(r, axis=1)
    v2 = np.sum(v * v, axis=1)
    rv = np.sum(r * v, axis=1)
    eps = 0.5 * v2 - mu / rn
    h = np.cross(r, v)
    hn = np.linalg.norm(h, axis=1)
    e_vec = ((v2 - mu / rn)[:, None] * r - rv[:, None] * v) / mu
    e = np.linalg.norm(e_vec, axis=1)
    p = hn * hn / mu
    q = p / np.maximum(1.0 + e, 1e-12)
    with np.errstate(divide="ignore", invalid="ignore"):
        a = np.where(np.abs(eps) > 1e-9, -mu / (2.0 * eps), np.nan)
    h_hat = np.divide(h, hn[:, None], out=np.zeros_like(h), where=hn[:, None] > 0.0)
    inc = np.arccos(np.clip(h_hat[:, 2], -1.0, 1.0))

    # Ascending node N = z_hat x h = [-hy, hx, 0]
    N = np.stack([-h[:, 1], h[:, 0], np.zeros(len(r))], axis=1)
    Nn = np.linalg.norm(N, axis=1)
    valid_node = (Nn > 1e-12) & (hn > 1e-12)
    raan = np.full(len(r), np.nan)
    arg_lat = np.full(len(r), np.nan)
    if np.any(valid_node):
        n_hat = N[valid_node] / Nn[valid_node, None]
        raan[valid_node] = np.mod(np.arctan2(n_hat[:, 1], n_hat[:, 0]), math.tau)
        m_hat = np.cross(h_hat[valid_node], n_hat)
        arg_lat[valid_node] = np.mod(
            np.arctan2(np.sum(r[valid_node] * m_hat, axis=1), np.sum(r[valid_node] * n_hat, axis=1)),
            math.tau,
        )

    return dict(
        a_m=a,
        e=e,
        inc_rad=inc,
        raan_rad=raan,
        arg_lat_rad=arg_lat,
        perigee_m=q,
        energy=eps,
    )


# =============================================================================
# Observer State Provider (Strictly Observer-Only Boundary)
# =============================================================================

class ObserverProvider:
    """Provides observer positions and velocities from trajectory.bin."""

    def __init__(self, scenario_path: Path, trajectory_path: Path):
        scenario = json.loads(Path(scenario_path).read_text(encoding="utf-8"))
        self.fps = float(scenario["fps"])
        self.n_observers = len(scenario["observers"])
        self._observer_offset = len(scenario["objects"])
        self._reader = TrajectoryReader(trajectory_path)

    def observer_states(self, times: np.ndarray | float, obs_indices: np.ndarray | int) -> tuple[np.ndarray, np.ndarray]:
        t = np.asarray(times, dtype=np.float64)
        obs = np.asarray(obs_indices, dtype=np.int64)
        if np.any(obs < 0) or np.any(obs >= self.n_observers):
            raise ValueError("Observer index out of range")
        return self._reader.sample(t, self._observer_offset + obs)

    def close(self) -> None:
        self._reader.close()


# =============================================================================
# Step 0: Load L1 and Inject Gaussian Noise
# =============================================================================

def load_l1_measurements(ideal_dir: Path, hours: float, fps: float) -> dict[str, np.ndarray]:
    total_frames = int(round(hours * 3600.0 * fps))
    paths = sorted(Path(ideal_dir).glob("l1-*.npz"))
    if not paths:
        raise FileNotFoundError(f"No l1-*.npz files found in {ideal_dir}")
    chunks = []
    for p in paths:
        with np.load(p) as z:
            mask = z["frame"] < total_frames
            if np.any(mask):
                chunks.append({
                    "measurement_id": z["measurement_id"][mask].astype(np.int64),
                    "frame": z["frame"][mask].astype(np.int64),
                    "observer": z["observer"][mask].astype(np.int64),
                    "ra_rad": z["ra_rad"][mask].astype(np.float64),
                    "dec_rad": z["dec_rad"][mask].astype(np.float64),
                })
    if not chunks:
        raise ValueError(f"No L1 measurements within first {hours} hours")
    return {k: np.concatenate([c[k] for c in chunks]) for k in chunks[0]}


def add_angle_noise(
    ra_rad: np.ndarray,
    dec_rad: np.ndarray,
    noise_arcsec: float,
    seed: int = 42,
) -> tuple[np.ndarray, float]:
    u = _radec_to_unit(ra_rad, dec_rad)
    if noise_arcsec <= 0.0:
        return u, 0.01 * ARCSEC_TO_RAD
    sigma_rad = float(noise_arcsec) * ARCSEC_TO_RAD
    rng = np.random.default_rng(seed)
    e1, e2 = _orthonormal_tangent_basis(u)
    n1 = rng.normal(0.0, sigma_rad, size=(len(u), 1))
    n2 = rng.normal(0.0, sigma_rad, size=(len(u), 1))
    u_noisy = u + n1 * e1 + n2 * e2
    u_noisy /= np.linalg.norm(u_noisy, axis=1, keepdims=True)
    return u_noisy, sigma_rad


# =============================================================================
# Stage M2: Constant-Velocity Tracklet Linking + Bias-Free Thinning
# =============================================================================

def _cv_predict_py(
    times: list[float],
    ux: list[float],
    uy: list[float],
    uz: list[float],
    t_target: float,
    sigma_rad: float,
) -> tuple[float, float, float, float]:
    """Constant-velocity linear prediction of unit LOS over recent window (scalar Python)."""
    n = len(times)
    if n == 1:
        return ux[0], uy[0], uz[0], 0.0
    w = 15 if n > 15 else n
    start = n - w
    t_sum = 0.0
    mx = 0.0
    my = 0.0
    mz = 0.0
    for k in range(start, n):
        t_sum += times[k]
        mx += ux[k]
        my += uy[k]
        mz += uz[k]
    inv_w = 1.0 / w
    t_mean = t_sum * inv_w
    mx *= inv_w
    my *= inv_w
    mz *= inv_w

    s_tt = 0.0
    sx = 0.0
    sy = 0.0
    sz = 0.0
    for k in range(start, n):
        dt = times[k] - t_mean
        s_tt += dt * dt
        sx += dt * ux[k]
        sy += dt * uy[k]
        sz += dt * uz[k]

    if s_tt > 0.0:
        inv_stt = 1.0 / s_tt
        dt_tgt = t_target - t_mean
        px = mx + sx * inv_stt * dt_tgt
        py = my + sy * inv_stt * dt_tgt
        pz = mz + sz * inv_stt * dt_tgt
        norm = math.sqrt(px * px + py * py + pz * pz)
        if norm > 1e-12:
            inv_n = 1.0 / norm
            px *= inv_n
            py *= inv_n
            pz *= inv_n
        else:
            px, py, pz = ux[-1], uy[-1], uz[-1]
        sigma_pred = sigma_rad * math.sqrt(inv_w + dt_tgt * dt_tgt * inv_stt)
    else:
        px, py, pz = ux[-1], uy[-1], uz[-1]
        sigma_pred = sigma_rad
    return px, py, pz, sigma_pred


def _thin_tracklet(
    t: np.ndarray,
    u: np.ndarray,
    noise_arcsec: float,
    sigma_meas_rad: float,
    max_samples: int = 40,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Thin tracklet to <= max_samples with local parabola/line bin reduction if S > 0."""
    n = len(t)
    if n <= max_samples:
        return t.copy(), u.copy(), np.full(n, sigma_meas_rad, dtype=np.float64)

    if noise_arcsec <= 0.0:
        # Noiseless: pick exact evenly spaced samples so curvature bias is strictly zero.
        idx = np.round(np.linspace(0, n - 1, max_samples)).astype(np.int64)
        return t[idx], u[idx], np.full(len(idx), sigma_meas_rad, dtype=np.float64)

    bins = np.array_split(np.arange(n), max_samples)
    t_out = np.empty(len(bins), dtype=np.float64)
    u_out = np.empty((len(bins), 3), dtype=np.float64)
    s_out = np.empty(len(bins), dtype=np.float64)

    for b_idx, idx in enumerate(bins):
        m = len(idx)
        tb = t[idx]
        ub = u[idx]
        if m == 1:
            t_out[b_idx] = tb[0]
            u_out[b_idx] = ub[0]
            s_out[b_idx] = sigma_meas_rad
            continue
        t_mid = float(np.mean(tb))
        dt = tb - t_mid
        t_out[b_idx] = t_mid
        u_ref = np.mean(ub, axis=0)
        u_ref /= np.linalg.norm(u_ref)
        e1, e2 = _orthonormal_tangent_basis(u_ref[None, :])[0][0], _orthonormal_tangent_basis(u_ref[None, :])[1][0]
        xy = np.column_stack([ub @ e1, ub @ e2])

        if m <= 3:
            # Linear fit in local tangent plane evaluated at dt=0 (mean since dt is centered).
            X = np.column_stack([np.ones(m), dt])
            coef, *_ = np.linalg.lstsq(X, xy, rcond=None)
            c0 = coef[0]
            # Exact variance factor (X^T X)^-1[0,0] = 1/m when centered
            var_factor = 1.0 / m
        else:
            # Local parabola in tangent plane evaluated at dt=0 avoids curvature bias.
            dt_scale = max(float(np.max(np.abs(dt))), 1e-6)
            dn = dt / dt_scale
            X = np.column_stack([np.ones(m), dn, dn * dn])
            XtX = X.T @ X
            try:
                XtX_inv = np.linalg.inv(XtX)
                coef = XtX_inv @ (X.T @ xy)
                c0 = coef[0]
                var_factor = max(float(XtX_inv[0, 0]), 1.0 / m)
            except np.linalg.LinAlgError:
                c0 = np.mean(xy, axis=0)
                var_factor = 1.0 / m

        u_fit = u_ref + c0[0] * e1 + c0[1] * e2
        u_fit /= np.linalg.norm(u_fit)
        u_out[b_idx] = u_fit
        s_out[b_idx] = sigma_meas_rad * math.sqrt(var_factor)

    return t_out, u_out, s_out


def run_m2(
    l1_data: dict[str, np.ndarray],
    u_noisy: np.ndarray,
    observer_provider: ObserverProvider,
    noise_arcsec: float,
    sigma_meas_rad: float,
    max_gap_frames: int = 10,
    max_samples: int = 40,
) -> list[dict[str, Any]]:
    """Per-observer frame-to-frame constant-velocity linking + tracklet thinning."""
    fps = observer_provider.fps
    frames = l1_data["frame"]
    obs = l1_data["observer"]
    mids = l1_data["measurement_id"]

    order = np.lexsort((mids, frames, obs))
    f_all = frames[order]
    o_all = obs[order]
    m_all = mids[order]
    u_all = u_noisy[order]

    raw_tracklets: list[dict[str, Any]] = []
    obs_breaks = np.flatnonzero(np.r_[True, o_all[1:] != o_all[:-1], True])

    for oi in range(len(obs_breaks) - 1):
        a_o, b_o = int(obs_breaks[oi]), int(obs_breaks[oi + 1])
        obs_id = int(o_all[a_o])
        f_o = f_all[a_o:b_o].tolist()
        m_o = m_all[a_o:b_o].tolist()
        ux_o = u_all[a_o:b_o, 0].tolist()
        uy_o = u_all[a_o:b_o, 1].tolist()
        uz_o = u_all[a_o:b_o, 2].tolist()

        f_breaks = np.flatnonzero(np.r_[True, f_all[a_o + 1 : b_o] != f_all[a_o : b_o - 1], True]).tolist()
        active: list[dict[str, Any]] = []
        inv_fps = 1.0 / fps
        gate_10 = math.radians(10.0)
        gate_2 = math.radians(2.0)

        for fi in range(len(f_breaks) - 1):
            fa, fb = f_breaks[fi], f_breaks[fi + 1]
            cur_f = f_o[fa]
            cur_t = cur_f * inv_fps

            if active:
                still_active = []
                for tr in active:
                    if cur_f - tr["frames"][-1] > max_gap_frames:
                        if len(tr["frames"]) >= 2:
                            raw_tracklets.append(tr)
                    else:
                        still_active.append(tr)
                active = still_active

            n_det = fb - fa
            n_act = len(active)
            if n_act == 1 and n_det == 1:
                tr = active[0]
                df = cur_f - tr["frames"][-1]
                if len(tr["frames"]) == 1:
                    px, py, pz = tr["ux"][0], tr["uy"][0], tr["uz"][0]
                    gate = gate_10 if df == 1 else gate_2
                else:
                    px, py, pz, sigma_p = _cv_predict_py(tr["times"], tr["ux"], tr["uy"], tr["uz"], cur_t, sigma_meas_rad)
                    gate = math.radians(1.0 * df + 0.8) + 6.0 * sigma_p
                    if gate > gate_10:
                        gate = gate_10
                dx = px - ux_o[fa]
                dy = py - uy_o[fa]
                dz = pz - uz_o[fa]
                lim = 2.0 * math.sin(0.5 * gate)
                if dx * dx + dy * dy + dz * dz <= lim * lim:
                    tr["frames"].append(cur_f)
                    tr["times"].append(cur_t)
                    tr["ux"].append(ux_o[fa])
                    tr["uy"].append(uy_o[fa])
                    tr["uz"].append(uz_o[fa])
                    tr["mids"].append(m_o[fa])
                else:
                    active.append({
                        "observer": obs_id,
                        "frames": [cur_f],
                        "times": [cur_t],
                        "ux": [ux_o[fa]],
                        "uy": [uy_o[fa]],
                        "uz": [uz_o[fa]],
                        "mids": [m_o[fa]],
                    })
                continue

            used_det = set()
            if n_act > 0:
                cand_pairs = []
                for ti, tr in enumerate(active):
                    df = cur_f - tr["frames"][-1]
                    if len(tr["frames"]) == 1:
                        px, py, pz = tr["ux"][0], tr["uy"][0], tr["uz"][0]
                        gate = gate_10 if df == 1 else gate_2
                    else:
                        px, py, pz, sigma_p = _cv_predict_py(tr["times"], tr["ux"], tr["uy"], tr["uz"], cur_t, sigma_meas_rad)
                        gate = math.radians(1.0 * df + 0.8) + 6.0 * sigma_p
                        if gate > gate_10:
                            gate = gate_10
                    lim = 2.0 * math.sin(0.5 * gate)
                    lim2 = lim * lim
                    for di in range(n_det):
                        idx_d = fa + di
                        dx = px - ux_o[idx_d]
                        dy = py - uy_o[idx_d]
                        dz = pz - uz_o[idx_d]
                        c2 = dx * dx + dy * dy + dz * dz
                        if c2 <= lim2:
                            cand_pairs.append((c2, ti, di))

                if cand_pairs:
                    cand_pairs.sort()
                    used_tr = set()
                    for _, ti, di in cand_pairs:
                        if ti in used_tr or di in used_det:
                            continue
                        used_tr.add(ti)
                        used_det.add(di)
                        tr = active[ti]
                        idx_d = fa + di
                        tr["frames"].append(cur_f)
                        tr["times"].append(cur_t)
                        tr["ux"].append(ux_o[idx_d])
                        tr["uy"].append(uy_o[idx_d])
                        tr["uz"].append(uz_o[idx_d])
                        tr["mids"].append(m_o[idx_d])

            for di in range(n_det):
                if di not in used_det:
                    idx_d = fa + di
                    active.append({
                        "observer": obs_id,
                        "frames": [cur_f],
                        "times": [cur_t],
                        "ux": [ux_o[idx_d]],
                        "uy": [uy_o[idx_d]],
                        "uz": [uz_o[idx_d]],
                        "mids": [m_o[idx_d]],
                    })

        for tr in active:
            if len(tr["frames"]) >= 2:
                raw_tracklets.append(tr)

    # Sort tracklets deterministically by (first_frame, observer) and thin.
    raw_tracklets.sort(key=lambda tr: (tr["frames"][0], tr["observer"], tr["mids"][0]))

    all_t_list = []
    all_obs_list = []
    tracklets: list[dict[str, Any]] = []
    for idx, tr in enumerate(raw_tracklets):
        t_raw = np.asarray(tr["times"], dtype=np.float64)
        u_raw = np.column_stack([tr["ux"], tr["uy"], tr["uz"]])
        t_thin, u_thin, s_thin = _thin_tracklet(t_raw, u_raw, noise_arcsec, sigma_meas_rad, max_samples=max_samples)
        e1, e2 = _orthonormal_tangent_basis(u_thin)
        tracklets.append({
            "tracklet_id": idx,
            "observer": tr["observer"],
            "n_raw": len(t_raw),
            "n_thinned": len(t_thin),
            "arc_duration_s": float(t_raw[-1] - t_raw[0]),
            "t_start": float(t_raw[0]),
            "t_end": float(t_raw[-1]),
            "measurement_ids": np.asarray(tr["mids"], dtype=np.int64),
            "t": t_thin,
            "u": u_thin,
            "e1": e1,
            "e2": e2,
            "sigma": s_thin,
        })
        all_t_list.append(t_thin)
        all_obs_list.append(np.full(len(t_thin), tr["observer"], dtype=np.int64))

    if tracklets:
        cat_t = np.concatenate(all_t_list)
        cat_o = np.concatenate(all_obs_list)
        p_obs, v_obs = observer_provider.observer_states(cat_t, cat_o)
        pos = 0
        for tr in tracklets:
            k = tr["n_thinned"]
            tr["obs_pos"] = p_obs[pos : pos + k]
            tr["obs_vel"] = v_obs[pos : pos + k]
            pos += k

    return tracklets


# =============================================================================
# Batch Weighted Levenberg-Marquardt Orbit Solver (Shared by M3, M4, M5)
# =============================================================================

def _eval_residuals_and_jacobian(
    x0: np.ndarray,
    t_epoch: float,
    t_obs: np.ndarray,
    obs_pos: np.ndarray,
    u_obs: np.ndarray,
    e1: np.ndarray,
    e2: np.ndarray,
    sigma: np.ndarray,
    mu: float,
    need_jac: bool = True,
) -> tuple[np.ndarray, np.ndarray, np.ndarray | None]:
    """Evaluate weighted tangent residuals for K states x0 (K, 6) at M measurements.

    Returns:
      chi2: (K,)
      res: (K, 2*M)
      J: (K, 2*M, 6) or None
    """
    k_states = x0.shape[0]
    m_obs = len(t_obs)
    r_rep = np.repeat(x0[:, :3], m_obs, axis=0)
    v_rep = np.repeat(x0[:, 3:], m_obs, axis=0)
    dt_rep = np.tile(t_obs - t_epoch, k_states)

    r1, _, Phi = propagate_two_body(r_rep, v_rep, dt_rep, mu=mu, compute_stm=need_jac)
    r1 = r1.reshape(k_states, m_obs, 3)

    dp = r1 - obs_pos[None, :, :]
    d = np.linalg.norm(dp, axis=2)
    valid_d = d > 1.0
    d_safe = np.where(valid_d, d, 1.0)
    l_pred = dp / d_safe[:, :, None]

    # Check front-hemisphere; if behind observer, penalize heavily.
    cos_ang = np.sum(l_pred * u_obs[None, :, :], axis=2)
    c1 = np.sum(l_pred * e1[None, :, :], axis=2)
    c2 = np.sum(l_pred * e2[None, :, :], axis=2)

    # Smooth large-angle penalty when cos_ang <= 0
    behind = cos_ang <= 0.0
    if np.any(behind):
        # Project onto unit sphere away from u_obs cleanly so chi2 grows monotonically
        r_ang = _angle_between_units(l_pred, np.broadcast_to(u_obs[None, :, :], l_pred.shape))
        norm_c = np.maximum(np.hypot(c1, c2), 1e-12)
        c1 = np.where(behind, (c1 / norm_c) * r_ang, c1)
        c2 = np.where(behind, (c2 / norm_c) * r_ang, c2)

    inv_s = 1.0 / sigma[None, :]
    r_e1 = c1 * inv_s
    r_e2 = c2 * inv_s
    res = np.empty((k_states, 2 * m_obs), dtype=np.float64)
    res[:, 0::2] = r_e1
    res[:, 1::2] = r_e2
    res = np.where(np.isfinite(res), res, 1e12)
    chi2 = np.sum(res * res, axis=1)
    chi2 = np.where(np.all(valid_d, axis=1) & np.all(np.isfinite(r1), axis=(1, 2)), chi2, 1e30)

    if not need_jac:
        return chi2, res, None

    Phi_top = Phi[:, :3, :].reshape(k_states, m_obs, 3, 6)
    e1_b = e1[None, :, :]
    e2_b = e2[None, :, :]
    w1 = (e1_b - c1[:, :, None] * l_pred) / (d_safe * sigma[None, :])[:, :, None]
    w2 = (e2_b - c2[:, :, None] * l_pred) / (d_safe * sigma[None, :])[:, :, None]

    J = np.empty((k_states, 2 * m_obs, 6), dtype=np.float64)
    J[:, 0::2, :] = np.einsum("kmi,kmij->kmj", w1, Phi_top)
    J[:, 1::2, :] = np.einsum("kmi,kmij->kmj", w2, Phi_top)
    J = np.where(np.isfinite(J), J, 0.0)
    return chi2, res, J


def _fit_states_lm_batch(
    x_init: np.ndarray,
    t_epoch: float,
    t_obs: np.ndarray,
    obs_pos: np.ndarray,
    u_obs: np.ndarray,
    e1: np.ndarray,
    e2: np.ndarray,
    sigma: np.ndarray,
    mu: float = MU_EARTH,
    max_iter: int = 20,
    lambda_init: float = 1e-2,
    lambda_floor: float = 1e-5,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Batch damped Levenberg-Marquardt for K initial 6-states.

    Uses isotropic scaling [1e5 m, 1e3 m/s] (never diag(H_s), which mixes
    transverse angular curvature into the weakly observed range direction).
    Returns (x_opt (K, 6), chi2 (K,), H_unreg (K, 6, 6)).
    """
    x = np.atleast_2d(np.asarray(x_init, dtype=np.float64)).copy()
    k = x.shape[0]
    if k == 0:
        return x, np.empty(0), np.empty((0, 6, 6))

    scale = np.array([1e5, 1e5, 1e5, 1e3, 1e3, 1e3], dtype=np.float64)
    lam = np.full(k, float(lambda_init), dtype=np.float64)
    chi2, res, J = _eval_residuals_and_jacobian(x, t_epoch, t_obs, obs_pos, u_obs, e1, e2, sigma, mu, need_jac=True)
    active = np.ones(k, dtype=bool)
    I6 = np.eye(6, dtype=np.float64)[None, :, :]

    for _ in range(max_iter):
        idx_act = np.flatnonzero(active)
        if len(idx_act) == 0:
            break
        Js = J[idx_act] * scale[None, None, :]
        H_s = np.einsum("kmi,kmj->kij", Js, Js)
        g_s = np.einsum("kmi,km->ki", Js, res[idx_act])
        A = H_s + lam[idx_act, None, None] * I6

        try:
            dx_s = np.linalg.solve(A, -g_s[:, :, None])[..., 0]
        except np.linalg.LinAlgError:
            dx_s = np.array([np.linalg.lstsq(A[i], -g_s[i], rcond=1e-12)[0] for i in range(len(idx_act))])

        dx = dx_s * scale[None, :]
        r_norm = np.linalg.norm(x[idx_act, :3], axis=1)
        dr_norm = np.linalg.norm(dx[:, :3], axis=1)
        cap = np.minimum(1.0, (0.3 * r_norm) / np.maximum(dr_norm, 1e-12))
        dx *= cap[:, None]

        x_try = x[idx_act] + dx
        r_try_norm = np.linalg.norm(x_try[:, :3], axis=1)
        v_try_norm = np.linalg.norm(x_try[:, 3:], axis=1)
        phys_ok = (r_try_norm > 0.5 * R_EARTH_M) & (r_try_norm < 1e10) & (v_try_norm < 5e5) & np.all(np.isfinite(x_try), axis=1)

        chi2_try = np.full(len(idx_act), 1e30)
        res_try = np.zeros_like(res[idx_act])
        if np.any(phys_ok):
            pok = np.flatnonzero(phys_ok)
            c_ok, r_ok, _ = _eval_residuals_and_jacobian(
                x_try[pok], t_epoch, t_obs, obs_pos, u_obs, e1, e2, sigma, mu, need_jac=False
            )
            chi2_try[pok] = c_ok
            res_try[pok] = r_ok

        improved = chi2_try < chi2[idx_act]
        need_j_local = np.flatnonzero(improved)
        if len(need_j_local):
            # Re-evaluate Jacobian only for accepted steps
            _, r_ok, j_ok = _eval_residuals_and_jacobian(
                x_try[need_j_local], t_epoch, t_obs, obs_pos, u_obs, e1, e2, sigma, mu, need_jac=True
            )
            for j_pos, local_i in enumerate(need_j_local):
                global_i = idx_act[local_i]
                dchi = chi2[global_i] - chi2_try[local_i]
                x[global_i] = x_try[local_i]
                chi2[global_i] = chi2_try[local_i]
                res[global_i] = r_ok[j_pos]
                J[global_i] = j_ok[j_pos]
                lam[global_i] = max(lam[global_i] * 0.1, lambda_floor)
                # A small gain only means convergence once damping is off; earlier it is just a short step.
                if dchi <= 1e-4 and lam[global_i] <= 10.0 * lambda_floor:
                    active[global_i] = False

        for local_i in np.flatnonzero(~improved):
            global_i = idx_act[local_i]
            lam[global_i] *= 6.0
            if lam[global_i] > 1e10:
                active[global_i] = False

    H_final = np.einsum("kmi,kmj->kij", J, J)
    return x, chi2, H_final


def _compute_cov_from_info(H: np.ndarray, prior_r_m: float = 2.0e6, prior_v_ms: float = 5.0e3) -> np.ndarray:
    prior_diag = np.array([1.0 / prior_r_m**2] * 3 + [1.0 / prior_v_ms**2] * 3, dtype=np.float64)
    H_reg = H + np.diag(prior_diag)
    # Equilibrate, then invert by eigenvalues: H spans > 16 decades, so a direct inverse is meaningless.
    d = 1.0 / np.sqrt(np.diag(H_reg))
    w, U = np.linalg.eigh(H_reg * d[:, None] * d[None, :])
    w = np.maximum(w, w[-1] * 1e-15)
    P = (U / w) @ U.T * d[:, None] * d[None, :]
    return 0.5 * (P + P.T)


# =============================================================================
# Stage M3: Grid + Admissible-Region Candidates per Tracklet
# =============================================================================

def _fit_los_and_rate(t: np.ndarray, u: np.ndarray, sigma: np.ndarray, t_ref: float) -> tuple[np.ndarray, np.ndarray, float]:
    """Fit local parabola/line to unit vectors to estimate (l_hat, l_dot, sigma_ldot) at t_ref."""
    dt = t - t_ref
    w = 1.0 / np.maximum(sigma, 1e-12)
    m = len(t)
    span = float(t[-1] - t[0])
    if m >= 4 and span > 0.0:
        dt_s = max(float(np.max(np.abs(dt))), 1e-6)
        dn = dt / dt_s
        X = np.column_stack([np.ones(m), dn, dn * dn]) * w[:, None]
        coef, *_ = np.linalg.lstsq(X, u * w[:, None], rcond=None)
        c0 = coef[0]
        c1 = coef[1] / dt_s
        sigma_ldot = float(np.mean(sigma)) / max(0.25 * span, 0.03)
    else:
        X = np.column_stack([np.ones(m), dt]) * w[:, None]
        coef, *_ = np.linalg.lstsq(X, u * w[:, None], rcond=None)
        c0 = coef[0]
        c1 = coef[1]
        s_tt = float(np.sum(dt * dt))
        sigma_ldot = float(np.mean(sigma)) / math.sqrt(max(s_tt, 1e-6))

    n0 = float(np.linalg.norm(c0))
    l_hat = c0 / n0
    l_dot = (c1 - float(np.dot(c1, l_hat)) * l_hat) / n0
    return l_hat, l_dot, sigma_ldot


def _m3_one_tracklet(
    tr: dict[str, Any],
    obs_pos_ref: np.ndarray,
    obs_vel_ref: np.ndarray,
    rho_grid: np.ndarray,
    mu: float = MU_EARTH,
) -> dict[str, Any]:
    t = tr["t"]
    u = tr["u"]
    e1 = tr["e1"]
    e2 = tr["e2"]
    sigma = tr["sigma"]
    obs_pos = tr["obs_pos"]
    k_ref = len(t) // 2  # reference = a real sample: a parabola over a long arc misses by arcminutes
    t_ref = float(t[k_ref])
    near = np.abs(t - t_ref) <= 5.0
    if np.count_nonzero(near) < 3:
        near = np.zeros(len(t), dtype=bool)
        near[max(0, k_ref - 1): k_ref + 2] = True
    _, l_dot, sigma_ldot = _fit_los_and_rate(t[near], u[near], sigma[near], t_ref)
    l_hat = u[k_ref]

    v_inf_max = 8000.0
    v_obs_par = float(np.dot(obs_vel_ref, l_hat))
    v_obs_perp = obs_vel_ref - v_obs_par * l_hat

    init_states = []
    init_rho_bins = []
    for r_bin, rho in enumerate(rho_grid):
        r_cand = obs_pos_ref + rho * l_hat
        r_mag = float(np.linalg.norm(r_cand))
        if r_mag < MIN_PERIGEE_M:
            continue
        v_max_sq = 2.0 * mu / r_mag + v_inf_max**2
        v_perp_vec = v_obs_perp + rho * l_dot
        v_perp_mag = float(np.linalg.norm(v_perp_vec))
        v_perp_min = max(0.0, v_perp_mag - rho * 4.0 * sigma_ldot)
        if v_perp_min * v_perp_min >= v_max_sq:
            continue
        v_par_max = math.sqrt(max(1.0e6, v_max_sq - min(v_perp_mag * v_perp_mag, 0.9 * v_max_sq)))
        for v_par in np.linspace(-v_par_max, v_par_max, 9):
            v_cand = v_perp_vec + v_par * l_hat
            init_states.append(np.concatenate([r_cand, v_cand]))
            init_rho_bins.append(r_bin)

    # Fallback if noisy l_dot rejected every rho
    if not init_states:
        for r_bin, rho in enumerate(rho_grid[:12]):
            r_cand = obs_pos_ref + rho * l_hat
            r_mag = float(np.linalg.norm(r_cand))
            if r_mag >= MIN_PERIGEE_M:
                v_cand = obs_vel_ref
                init_states.append(np.concatenate([r_cand, v_cand]))
                init_rho_bins.append(r_bin)

    if not init_states:
        return {
            "t_ref": t_ref,
            "obs_pos_ref": obs_pos_ref,
            "l_hat": l_hat,
            "l_dot": l_dot,
            "candidates": [],
            "range_constrained": False,
            "rel_sigma_rho": None,
            "rho_min_m": None,
            "rho_max_m": None,
            "rho_best_m": None,
        }

    x0_all = np.asarray(init_states, dtype=np.float64)
    rho_bins_arr = np.asarray(init_rho_bins, dtype=np.int64)

    # Fast grid screening on <= 6 subsampled points: keep best 2 per rho bin + top 16 overall
    m = len(t)
    if len(x0_all) > 48:
        sub = np.round(np.linspace(0, m - 1, min(m, 6))).astype(np.int64)
        chi2_pre, _, _ = _eval_residuals_and_jacobian(
            x0_all, t_ref, t[sub], obs_pos[sub], u[sub], e1[sub], e2[sub], sigma[sub], mu, need_jac=False
        )
        sel_set: list[int] = []
        seen = set()
        for r_bin in np.unique(rho_bins_arr):
            in_bin = np.flatnonzero(rho_bins_arr == r_bin)
            top_in_bin = in_bin[np.argsort(chi2_pre[in_bin])[:2]]
            for idx_b in top_in_bin:
                ib = int(idx_b)
                if ib not in seen:
                    seen.add(ib)
                    sel_set.append(ib)
        for idx_b in np.argsort(chi2_pre)[:12]:
            ib = int(idx_b)
            if ib not in seen:
                seen.add(ib)
                sel_set.append(ib)
        x0_run = x0_all[np.asarray(sel_set, dtype=np.int64)]
    else:
        x0_run = x0_all

    # Two-stage LM when m > 12: quick coarse LM on 10 subsampled points, deduplicate, then polish all m points
    if m > 12:
        sub_c = np.round(np.linspace(0, m - 1, 10)).astype(np.int64)
        x_c, c_c, _ = _fit_states_lm_batch(
            x0_run, t_ref, t[sub_c], obs_pos[sub_c], u[sub_c], e1[sub_c], e2[sub_c], sigma[sub_c],
            mu=mu, max_iter=12, lambda_init=1e-2, lambda_floor=1e-5,
        )
        # Keep physically valid and deduplicated coarse solutions (plus top 12 by coarse chi2)
        el_c = orbital_elements(x_c[:, :3], x_c[:, 3:], mu=mu)
        ok_c = np.flatnonzero((el_c["perigee_m"] >= MIN_PERIGEE_M) & np.isfinite(c_c))
        if len(ok_c) == 0:
            ok_c = np.argsort(c_c)[:min(len(x_c), 12)]
        else:
            ok_c = ok_c[np.argsort(c_c[ok_c])]
        coarse_keep = []
        for idx_c in ok_c:
            xi = x_c[int(idx_c)]
            rho_i = float(np.linalg.norm(xi[:3] - obs_pos_ref))
            dup = False
            for xk in coarse_keep:
                if np.linalg.norm(xi[:3] - xk[:3]) < max(5e3, 0.03 * rho_i) and np.linalg.norm(xi[3:] - xk[3:]) < 15.0:
                    dup = True
                    break
            if not dup:
                coarse_keep.append(xi)
            if len(coarse_keep) >= 32:
                break
        x0_polish = np.asarray(coarse_keep, dtype=np.float64)
        x_opt, chi2_opt, H_opt = _fit_states_lm_batch(
            x0_polish, t_ref, t, obs_pos, u, e1, e2, sigma, mu=mu, max_iter=30, lambda_init=1e-3, lambda_floor=1e-9
        )
    else:
        x_opt, chi2_opt, H_opt = _fit_states_lm_batch(
            x0_run, t_ref, t, obs_pos, u, e1, e2, sigma, mu=mu, max_iter=30, lambda_init=1e-2, lambda_floor=1e-9
        )

    # Physical validity filter: perigee >= 6378 km + 100 km
    elems = orbital_elements(x_opt[:, :3], x_opt[:, 3:], mu=mu)
    phys_mask = (elems["perigee_m"] >= MIN_PERIGEE_M) & np.isfinite(chi2_opt) & np.all(np.isfinite(x_opt), axis=1)

    valid_idx = np.flatnonzero(phys_mask)
    if len(valid_idx) == 0:
        return {
            "t_ref": t_ref,
            "obs_pos_ref": obs_pos_ref,
            "l_hat": l_hat,
            "l_dot": l_dot,
            "candidates": [],
            "range_constrained": False,
            "rel_sigma_rho": None,
            "rho_min_m": None,
            "rho_max_m": None,
            "rho_best_m": None,
        }

    # Sort valid candidates by chi2 ascending
    valid_idx = valid_idx[np.argsort(chi2_opt[valid_idx])]
    chi2_min = float(chi2_opt[valid_idx[0]])
    dof = max(1, 2 * m - 6)
    chi2_thresh = max(16.0, dof + 5.0 * math.sqrt(2.0 * dof) + 12.0)

    # Acceptable chi2 window: within noise threshold AND within Delta-chi2 <= 25 of best
    # (If even best exceeds chi2_thresh, e.g., extreme flyby, keep best few with smallest chi2).
    if chi2_min <= chi2_thresh:
        acc_cutoff = min(chi2_thresh, chi2_min + 25.0)
        keep = [int(i) for i in valid_idx if chi2_opt[i] <= acc_cutoff]
    else:
        keep = [int(i) for i in valid_idx[:3]]

    # Deduplicate distinct solutions in (range, velocity) space
    candidates = []
    for i in keep:
        xi = x_opt[i]
        rho_i = float(np.linalg.norm(xi[:3] - obs_pos_ref))
        is_dup = False
        for c in candidates:
            dr = float(np.linalg.norm(xi[:3] - c["state"][:3]))
            dv = float(np.linalg.norm(xi[3:] - c["state"][3:]))
            if dr < max(5e3, 0.05 * rho_i) and dv < 20.0:
                is_dup = True
                break
        if not is_dup:
            P_i = _compute_cov_from_info(H_opt[i])
            candidates.append({
                "state": xi,
                "cov": P_i,
                "chi2": float(chi2_opt[i]),
                "rho_m": rho_i,
                "a_m": float(elems["a_m"][i]) if math.isfinite(elems["a_m"][i]) else None,
                "e": float(elems["e"][i]),
                "perigee_m": float(elems["perigee_m"][i]),
                "is_hyperbolic": bool(elems["energy"][i] >= 0.0),
            })

    rhos = [c["rho_m"] for c in candidates]
    rho_min = min(rhos)
    rho_max = max(rhos)
    rho_best = candidates[0]["rho_m"]
    P_best = candidates[0]["cov"]
    l_best = (candidates[0]["state"][:3] - obs_pos_ref) / max(rho_best, 1.0)
    sigma_rho = math.sqrt(max(0.0, float(l_best @ P_best[:3, :3] @ l_best)))
    rel_sigma_rho = sigma_rho / max(rho_best, 1.0)
    range_constrained = bool((rho_max / max(rho_min, 1.0) < 2.0) and (rel_sigma_rho < 0.30))

    return {
        "t_ref": t_ref,
        "obs_pos_ref": obs_pos_ref,
        "l_hat": l_hat,
        "l_dot": l_dot,
        "candidates": candidates,
        "range_constrained": range_constrained,
        "rel_sigma_rho": rel_sigma_rho,
        "rho_min_m": rho_min,
        "rho_max_m": rho_max,
        "rho_best_m": rho_best,
    }


def run_m3(
    tracklets: list[dict[str, Any]],
    observer_provider: ObserverProvider,
    mu: float = MU_EARTH,
) -> list[dict[str, Any]]:
    if not tracklets:
        return []
    t_refs = np.array([tr["t"][len(tr["t"]) // 2] for tr in tracklets], dtype=np.float64)
    obs_ids = np.array([tr["observer"] for tr in tracklets], dtype=np.int64)
    p_refs, v_refs = observer_provider.observer_states(t_refs, obs_ids)
    rho_grid = np.geomspace(1e3, 5e6, 24)
    workers = min(8, os.cpu_count() or 1)
    if len(tracklets) < 16 or workers == 1:
        return [_m3_one_tracklet(tr, p_refs[i], v_refs[i], rho_grid, mu=mu) for i, tr in enumerate(tracklets)]
    with ProcessPoolExecutor(workers) as pool:
        return list(pool.map(_m3_one_tracklet, tracklets, p_refs, v_refs, [rho_grid] * len(tracklets), chunksize=4))


# =============================================================================
# Stage M4: Associate Tracklets Across Observers & Time
# =============================================================================

def _gate_candidates_against_tracklets(
    cand_states: np.ndarray,
    cand_covs: np.ndarray,
    t_cands: np.ndarray,
    target_indices: list[int],
    target_t_refs: np.ndarray,
    target_obs_pos: np.ndarray,
    target_obs_vel: np.ndarray,
    target_l_hat: np.ndarray,
    target_l_dot: np.ndarray,
    target_e1: np.ndarray,
    target_e2: np.ndarray,
    target_sigma: np.ndarray,
    target_arc: np.ndarray,
    mu: float = MU_EARTH,
) -> tuple[np.ndarray, np.ndarray]:
    """Propagate K candidates to U unassigned tracklets, return (d2 (K, U), ok (K, U))."""
    k_c = len(cand_states)
    u_t = len(target_indices)
    if k_c == 0 or u_t == 0:
        return np.empty((k_c, u_t)), np.empty((k_c, u_t), dtype=bool)

    r_rep = np.repeat(cand_states[:, :3], u_t, axis=0)
    v_rep = np.repeat(cand_states[:, 3:], u_t, axis=0)
    dt_rep = np.tile(target_t_refs, k_c) - np.repeat(t_cands, u_t)

    r_pred, v_pred, Phi = propagate_two_body(r_rep, v_rep, dt_rep, mu=mu, compute_stm=True)
    r_pred = r_pred.reshape(k_c, u_t, 3)
    v_pred = v_pred.reshape(k_c, u_t, 3)
    Phi = Phi.reshape(k_c, u_t, 6, 6)

    dp = r_pred - target_obs_pos[None, :, :]
    d = np.linalg.norm(dp, axis=2)
    l_pred = dp / np.maximum(d, 1.0)[:, :, None]
    cos_ang = np.sum(l_pred * target_l_hat[None, :, :], axis=2)

    # Angular innovation in target tangent plane
    nu = np.stack([
        np.sum(l_pred * target_e1[None, :, :], axis=2),
        np.sum(l_pred * target_e2[None, :, :], axis=2),
    ], axis=-1)

    # Propagated covariance with second-order orbital curvature sagitta inflation: Phi @ P @ Phi^T
    P_pred = np.einsum("kuij,kjl,kuml->kuim", Phi, cand_covs, Phi)
    trace_p_pos = P_pred[:, :, 0, 0] + P_pred[:, :, 1, 1] + P_pred[:, :, 2, 2]
    sigma_pos = np.sqrt(np.maximum(trace_p_pos, 0.0))
    # Only add sagitta variance when position uncertainty exceeds 50 km
    sigma_sag = np.where(sigma_pos > 5e4, np.minimum(2.0e6, 0.5 * (sigma_pos**2) / R_EARTH_M), 0.0)
    P_rr = P_pred[:, :, :3, :3] + (sigma_sag**2)[:, :, None, None] * np.eye(3)[None, None, :, :]

    # Measurement Jacobian H_ang (K, U, 2, 3) with respect to r_pred
    d_safe = np.maximum(d, 1.0)
    H1 = (target_e1[None, :, :] - nu[:, :, 0:1] * l_pred) / d_safe[:, :, None]
    H2 = (target_e2[None, :, :] - nu[:, :, 1:2] * l_pred) / d_safe[:, :, None]
    H_r = np.stack([H1, H2], axis=2)

    S = np.einsum("kuai,kuij,kubj->kuab", H_r, P_rr, H_r)
    R_diag = (target_sigma**2)[None, :]
    S[:, :, 0, 0] += R_diag
    S[:, :, 1, 1] += R_diag

    det = S[:, :, 0, 0] * S[:, :, 1, 1] - S[:, :, 0, 1] * S[:, :, 1, 0]
    inv_det = np.where(det > 1e-30, 1.0 / det, 0.0)
    S_inv_nu0 = inv_det * (S[:, :, 1, 1] * nu[:, :, 0] - S[:, :, 0, 1] * nu[:, :, 1])
    S_inv_nu1 = inv_det * (-S[:, :, 1, 0] * nu[:, :, 0] + S[:, :, 0, 0] * nu[:, :, 1])
    d2 = nu[:, :, 0] * S_inv_nu0 + nu[:, :, 1] * S_inv_nu1

    # Angular-rate pre-filter for tracklets with sufficient arc (>= 1s) to cut crossing false alarms
    dv_rel = v_pred - target_obs_vel[None, :, :]
    l_dot_pred = (dv_rel - np.sum(dv_rel * l_pred, axis=2, keepdims=True) * l_pred) / d_safe[:, :, None]
    ldot_diff = np.linalg.norm(l_dot_pred - target_l_dot[None, :, :], axis=2)
    rate_gate = np.where(target_arc[None, :] >= 1.0, np.radians(2.0) + 6.0 * (target_sigma[None, :] / np.maximum(target_arc[None, :], 0.1)), 1e9)

    ok = (
        (d > 100.0)
        & (cos_ang > 0.5)  # within 60 deg hemisphere
        & (det > 1e-30)
        & np.isfinite(d2)
        & (d2 <= 36.0)
        & (ldot_diff <= rate_gate)
    )
    return d2, ok


def _fit_joint_tracklets(
    tracklets: list[dict[str, Any]],
    indices: list[int],
    x_init: np.ndarray,
    t_init: float,
    mu: float = MU_EARTH,
    max_iter: int = 40,
    lambda_floor: float = 1e-9,
) -> dict[str, Any] | None:
    """Joint weighted LM fit over a set of tracklets; returns None if unphysical or rejected."""
    sel = [tracklets[i] for i in indices]
    t_obs = np.concatenate([tr["t"] for tr in sel])
    obs_pos = np.concatenate([tr["obs_pos"] for tr in sel])
    u_obs = np.concatenate([tr["u"] for tr in sel])
    e1 = np.concatenate([tr["e1"] for tr in sel])
    e2 = np.concatenate([tr["e2"] for tr in sel])
    sigma = np.concatenate([tr["sigma"] for tr in sel])

    t_epoch = 0.5 * (float(np.min(t_obs)) + float(np.max(t_obs)))
    # Propagate initial guess to t_epoch
    r_s, v_s, _ = propagate_two_body(x_init[:3], x_init[3:], t_epoch - t_init, mu=mu, compute_stm=False)
    x_start = np.concatenate([r_s[0], v_s[0]])
    if not np.all(np.isfinite(x_start)) or np.linalg.norm(x_start[:3]) < 0.5 * R_EARTH_M:
        return None

    x_opt, chi2_arr, H_opt = _fit_states_lm_batch(
        x_start[None, :], t_epoch, t_obs, obs_pos, u_obs, e1, e2, sigma,
        mu=mu, max_iter=max_iter, lambda_init=0.5, lambda_floor=lambda_floor,
    )
    x_sol = x_opt[0]
    chi2_tot = float(chi2_arr[0])
    if not np.isfinite(chi2_tot) or not np.all(np.isfinite(x_sol)):
        return None

    elems = orbital_elements(x_sol[:3], x_sol[3:], mu=mu)
    if float(elems["perigee_m"][0]) < MIN_PERIGEE_M:
        return None

    dof = max(1, 2 * len(t_obs) - 6)
    tot_thresh = max(18.0, dof + 5.0 * math.sqrt(2.0 * dof) + 16.0)
    if chi2_tot > tot_thresh:
        return None

    # Per-tracklet chi2 verification so one bad short tracklet cannot hide inside a large group.
    _, res_all, _ = _eval_residuals_and_jacobian(
        x_sol[None, :], t_epoch, t_obs, obs_pos, u_obs, e1, e2, sigma, mu, need_jac=False
    )
    res_vec = res_all[0]
    pos = 0
    for tr in sel:
        m_t = tr["n_thinned"]
        r_t = res_vec[2 * pos : 2 * (pos + m_t)]
        chi2_t = float(np.sum(r_t * r_t))
        k_t = 2 * m_t
        t_thresh = max(16.0, k_t + 5.0 * math.sqrt(2.0 * k_t) + 12.0)
        if chi2_t > t_thresh:
            return None
        pos += m_t

    cov = _compute_cov_from_info(H_opt[0])
    return {
        "t_epoch": t_epoch,
        "state": x_sol,
        "cov": cov,
        "chi2": chi2_tot,
        "dof": dof,
        "is_hyperbolic": bool(elems["energy"][0] >= 0.0),
    }


def run_m4(
    tracklets: list[dict[str, Any]],
    m3_results: list[dict[str, Any]],
    mu: float = MU_EARTH,
) -> list[dict[str, Any]]:
    """Associate tracklets starting from best-constrained seeds."""
    n_t = len(tracklets)
    if n_t == 0:
        return []

    # Precompute target metadata arrays for fast vectorized gating
    t_refs = np.array([m["t_ref"] for m in m3_results], dtype=np.float64)
    obs_pos_refs = np.array([m["obs_pos_ref"] for m in m3_results], dtype=np.float64)
    obs_vel_refs = np.array([tr["obs_vel"][len(tr["t"]) // 2] for tr in tracklets], dtype=np.float64)
    l_hats = np.array([m["l_hat"] for m in m3_results], dtype=np.float64)
    l_dots = np.array([m["l_dot"] for m in m3_results], dtype=np.float64)
    e1_refs, e2_refs = _orthonormal_tangent_basis(l_hats)
    sigmas = np.array([float(tr["sigma"][len(tr["t"]) // 2]) for tr in tracklets], dtype=np.float64)
    arcs = np.array([tr["arc_duration_s"] for tr in tracklets], dtype=np.float64)

    # Order seeds: range_constrained first, then smallest rel_sigma_rho, then longest arc
    def _seed_key(i: int) -> tuple[int, float, float]:
        m = m3_results[i]
        has_cand = 0 if m["candidates"] else 1
        rc = 0 if m["range_constrained"] else 1
        rs = m["rel_sigma_rho"] if m["rel_sigma_rho"] is not None else 1e9
        return (has_cand, rc, rs, -tracklets[i]["arc_duration_s"])

    seed_order = sorted(range(n_t), key=_seed_key)
    assigned = np.zeros(n_t, dtype=bool)
    groups: list[dict[str, Any]] = []

    for seed in seed_order:
        if assigned[seed]:
            continue
        assigned[seed] = True
        m_seed = m3_results[seed]
        if not m_seed["candidates"]:
            groups.append({
                "tracklet_indices": [seed],
                "fit": None,
            })
            continue

        group_idx = [seed]
        group_fit: dict[str, Any] | None = None

        # Step 1: When group has 1 tracklet, propagate seed's candidate set to find first partner.
        unassigned = [j for j in range(n_t) if not assigned[j]]
        if unassigned:
            cands = m_seed["candidates"]
            c_states = np.array([c["state"] for c in cands], dtype=np.float64)
            c_covs = np.array([c["cov"] for c in cands], dtype=np.float64)
            c_times = np.full(len(cands), m_seed["t_ref"], dtype=np.float64)
            u_arr = np.asarray(unassigned, dtype=np.int64)

            d2, ok = _gate_candidates_against_tracklets(
                c_states, c_covs, c_times, unassigned,
                t_refs[u_arr], obs_pos_refs[u_arr], obs_vel_refs[u_arr],
                l_hats[u_arr], l_dots[u_arr], e1_refs[u_arr], e2_refs[u_arr],
                sigmas[u_arr], arcs[u_arr], mu=mu,
            )

            # Rank unassigned tracklets by minimum Mahalanobis d2 across seed candidates
            best_d2_per_u = np.where(np.any(ok, axis=0), np.min(np.where(ok, d2, 1e30), axis=0), 1e30)
            passing_u = np.flatnonzero(best_d2_per_u < 1e29)
            passing_u = passing_u[np.argsort(best_d2_per_u[passing_u])]

            best_partner = None
            best_partner_fit = None
            best_score = 1e30
            # Test up to top 20 gating candidates to pick clean first pair
            for u_pos in passing_u[:20]:
                j = unassigned[int(u_pos)]
                ok_cands = np.flatnonzero(ok[:, int(u_pos)])
                ok_cands = ok_cands[np.argsort(d2[ok_cands, int(u_pos)])]
                for ci in ok_cands[:3]:
                    fit = _fit_joint_tracklets(
                        tracklets, [seed, j], c_states[int(ci)], m_seed["t_ref"], mu=mu
                    )
                    if fit is not None:
                        red_chi2 = fit["chi2"] / max(1, fit["dof"])
                        if red_chi2 < best_score:
                            best_score = red_chi2
                            best_partner = j
                            best_partner_fit = fit
                        break

            if best_partner is not None and best_partner_fit is not None:
                assigned[best_partner] = True
                group_idx.append(best_partner)
                group_fit = best_partner_fit

        # Step 2: Grow group iteratively using the fitted joint orbit + covariance.
        if group_fit is not None:
            while True:
                unassigned = [j for j in range(n_t) if not assigned[j]]
                if not unassigned:
                    break
                u_arr = np.asarray(unassigned, dtype=np.int64)
                d2, ok = _gate_candidates_against_tracklets(
                    group_fit["state"][None, :],
                    group_fit["cov"][None, :, :],
                    np.array([group_fit["t_epoch"]], dtype=np.float64),
                    unassigned,
                    t_refs[u_arr], obs_pos_refs[u_arr], obs_vel_refs[u_arr],
                    l_hats[u_arr], l_dots[u_arr], e1_refs[u_arr], e2_refs[u_arr],
                    sigmas[u_arr], arcs[u_arr], mu=mu,
                )
                passing_u = np.flatnonzero(ok[0])
                if len(passing_u) == 0:
                    break
                passing_u = passing_u[np.argsort(d2[0, passing_u])]

                added = False
                for u_pos in passing_u[:15]:
                    j = unassigned[int(u_pos)]
                    fit_new = _fit_joint_tracklets(
                        tracklets, group_idx + [j], group_fit["state"], group_fit["t_epoch"], mu=mu
                    )
                    if fit_new is not None:
                        assigned[j] = True
                        group_idx.append(j)
                        group_fit = fit_new
                        added = True
                        break
                if not added:
                    break

        if group_fit is None:
            # Singleton: retain best M3 candidate
            c0 = m_seed["candidates"][0]
            group_fit = {
                "t_epoch": m_seed["t_ref"],
                "state": c0["state"],
                "cov": c0["cov"],
                "chi2": c0["chi2"],
                "dof": max(1, 2 * tracklets[seed]["n_thinned"] - 6),
                "is_hyperbolic": c0["is_hyperbolic"],
            }

        groups.append({
            "tracklet_indices": group_idx,
            "fit": group_fit,
        })

    return groups


# =============================================================================
# Stage M5: Batch Least Squares Refinement per Group
# =============================================================================

def run_m5(
    tracklets: list[dict[str, Any]],
    m3_results: list[dict[str, Any]],
    groups: list[dict[str, Any]],
    mu: float = MU_EARTH,
) -> list[dict[str, Any]]:
    """Final batch weighted least-squares fit per group -> epoch state & covariance."""
    catalog: list[dict[str, Any]] = []
    for gid, grp in enumerate(groups):
        indices = grp["tracklet_indices"]
        fit_init = grp["fit"]
        sel = [tracklets[i] for i in indices]
        t_first = min(tr["t_start"] for tr in sel)
        t_last = max(tr["t_end"] for tr in sel)
        t_mid = 0.5 * (t_first + t_last)
        observers = sorted({int(tr["observer"]) for tr in sel})

        if fit_init is None:
            catalog.append({
                "group_id": gid,
                "tracklet_indices": indices,
                "n_tracklets": len(indices),
                "observers": observers,
                "t_first_s": t_first,
                "t_last_s": t_last,
                "t_epoch_s": t_mid,
                "state": None,
                "cov": None,
                "chi2": None,
                "dof": None,
                "is_hyperbolic": None,
            })
            continue

        t_obs = np.concatenate([tr["t"] for tr in sel])
        obs_pos = np.concatenate([tr["obs_pos"] for tr in sel])
        u_obs = np.concatenate([tr["u"] for tr in sel])
        e1 = np.concatenate([tr["e1"] for tr in sel])
        e2 = np.concatenate([tr["e2"] for tr in sel])
        sigma = np.concatenate([tr["sigma"] for tr in sel])

        r_m, v_m, _ = propagate_two_body(
            fit_init["state"][:3], fit_init["state"][3:], t_mid - fit_init["t_epoch"], mu=mu, compute_stm=False
        )
        x_start = np.concatenate([r_m[0], v_m[0]])
        if len(indices) >= 2:
            # High-precision batch Gauss-Newton/LM with tiny floor
            x_opt, chi2_arr, H_opt = _fit_states_lm_batch(
                x_start[None, :], t_mid, t_obs, obs_pos, u_obs, e1, e2, sigma,
                mu=mu, max_iter=40, lambda_init=1e-2, lambda_floor=1e-12,
            )
            x_fin = x_opt[0]
            chi2_fin = float(chi2_arr[0])
            cov_fin = _compute_cov_from_info(H_opt[0])
        else:
            x_fin = x_start
            chi2_fin = float(fit_init["chi2"])
            _, _, Phi = propagate_two_body(
                fit_init["state"][:3], fit_init["state"][3:], t_mid - fit_init["t_epoch"], mu=mu, compute_stm=True
            )
            cov_fin = Phi[0] @ fit_init["cov"] @ Phi[0].T

        elems = orbital_elements(x_fin[:3], x_fin[3:], mu=mu)
        catalog.append({
            "group_id": gid,
            "tracklet_indices": indices,
            "n_tracklets": len(indices),
            "observers": observers,
            "t_first_s": t_first,
            "t_last_s": t_last,
            "t_epoch_s": t_mid,
            "state": x_fin.tolist(),
            "cov": cov_fin.tolist(),
            "chi2": chi2_fin if math.isfinite(chi2_fin) else None,
            "dof": max(1, 2 * len(t_obs) - 6),
            "is_hyperbolic": bool(elems["energy"][0] >= 0.0),
        })

    return catalog


# =============================================================================
# Chain Orchestrator (Writes Output Before evaluate() Is Ever Called)
# =============================================================================

def _sanitize_json(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json(v) for v in obj]
    if isinstance(obj, tuple):
        return [_sanitize_json(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)):
        val = float(obj)
        return val if math.isfinite(val) else None
    if isinstance(obj, np.ndarray):
        return _sanitize_json(obj.tolist())
    if isinstance(obj, (np.bool_, bool)):
        return bool(obj)
    return obj


def run_chain(
    ideal_dir: Path,
    scenario_path: Path,
    trajectory_path: Path,
    noise_arcsec: float,
    hours: float,
    chain_out_path: Path,
    seed: int = 42,
) -> Path:
    """Execute M2->M3->M4->M5 strictly on L1 + observer states and write result to disk."""
    provider = ObserverProvider(scenario_path, trajectory_path)
    try:
        l1 = load_l1_measurements(ideal_dir, hours, provider.fps)
        u_noisy, sigma_rad = add_angle_noise(l1["ra_rad"], l1["dec_rad"], noise_arcsec, seed=seed)

        t0 = time.perf_counter()
        tracklets = run_m2(l1, u_noisy, provider, noise_arcsec, sigma_rad)
        t_m2 = time.perf_counter() - t0

        t0 = time.perf_counter()
        m3_results = run_m3(tracklets, provider, mu=MU_EARTH)
        t_m3 = time.perf_counter() - t0
    finally:
        provider.close()

    t0 = time.perf_counter()
    groups = run_m4(tracklets, m3_results, mu=MU_EARTH)
    t_m4 = time.perf_counter() - t0

    t0 = time.perf_counter()
    catalog = run_m5(tracklets, m3_results, groups, mu=MU_EARTH)
    t_m5 = time.perf_counter() - t0

    chain_payload = {
        "noise_arcsec": float(noise_arcsec),
        "hours": float(hours),
        "seed": int(seed),
        "wall_s": {"M2": t_m2, "M3": t_m3, "M4": t_m4, "M5": t_m5},
        "tracklets": [
            {
                "tracklet_id": tr["tracklet_id"],
                "observer": tr["observer"],
                "n_raw": tr["n_raw"],
                "n_thinned": tr["n_thinned"],
                "arc_duration_s": tr["arc_duration_s"],
                "t_start": tr["t_start"],
                "t_end": tr["t_end"],
                "measurement_ids": tr["measurement_ids"].tolist(),
                "t_ref": m3_results[i]["t_ref"],
                "range_constrained": m3_results[i]["range_constrained"],
                "rel_sigma_rho": m3_results[i]["rel_sigma_rho"],
                "rho_best_m": m3_results[i]["rho_best_m"],
                "candidate_rhos_m": [c["rho_m"] for c in m3_results[i]["candidates"]],
                "n_candidates": len(m3_results[i]["candidates"]),
            }
            for i, tr in enumerate(tracklets)
        ],
        "groups": catalog,
    }
    chain_out_path = Path(chain_out_path)
    chain_out_path.parent.mkdir(parents=True, exist_ok=True)
    chain_out_path.write_text(json.dumps(_sanitize_json(chain_payload), allow_nan=False), encoding="utf-8")
    return chain_out_path


# =============================================================================
# Evaluation ONLY (Exclusive Access to Truth Files & Object States)
# =============================================================================

def _wrap_deg_diff(a_rad: float, b_rad: float) -> float | None:
    if not (math.isfinite(a_rad) and math.isfinite(b_rad)):
        return None
    d = math.degrees(a_rad - b_rad)
    return abs((d + 180.0) % 360.0 - 180.0)


def _summary_stats(vals: list[float | None]) -> dict[str, float | None]:
    clean = [float(v) for v in vals if v is not None and math.isfinite(v)]
    if not clean:
        return {"median": None, "p85": None, "count": 0}
    arr = np.asarray(clean, dtype=np.float64)
    return {
        "median": float(np.median(arr)),
        "p85": float(np.percentile(arr, 85.0)),
        "count": int(len(arr)),
    }


def evaluate(
    chain_result_path: Path,
    eval_dir: Path,
    scenario_path: Path,
    trajectory_path: Path,
    output_path: Path,
) -> dict[str, Any]:
    """Read saved chain result from disk and evaluate against truth-*.npz and object states."""
    t_eval_start = time.perf_counter()
    chain = json.loads(Path(chain_result_path).read_text(encoding="utf-8"))
    hours = float(chain["hours"])

    scenario = json.loads(Path(scenario_path).read_text(encoding="utf-8"))
    fps = float(scenario["fps"])
    total_frames = int(round(hours * 3600.0 * fps))
    id_to_obj_idx = {int(o["instance_id"]): idx for idx, o in enumerate(scenario["objects"])}
    n_objects = len(scenario["objects"])
    mu = float(scenario["dynamics"]["gravity_mu_m3_s2"])

    l1_paths = sorted(Path(eval_dir).glob("l1-*.npz"))
    truth_paths = sorted(Path(eval_dir).glob("truth-*.npz"))
    if not truth_paths:
        raise FileNotFoundError(f"No truth-*.npz files found in {eval_dir}")
    if len(l1_paths) != len(truth_paths):
        raise ValueError("Mismatched l1 and truth chunk counts")

    mid_chunks = []
    iid_chunks = []
    obs_chunks = []
    frm_chunks = []
    for lp, tp in zip(l1_paths, truth_paths):
        with np.load(lp) as lz, np.load(tp) as tz:
            f = lz["frame"]
            mask = f < total_frames
            if np.any(mask):
                frm_chunks.append(f[mask].astype(np.int64))
                obs_chunks.append(lz["observer"][mask].astype(np.int64))
                mid_chunks.append(tz["measurement_id"][mask].astype(np.int64))
                iid_chunks.append(tz["instance_id"][mask].astype(np.int64))

    tr_frame = np.concatenate(frm_chunks)
    tr_obs = np.concatenate(obs_chunks)
    tr_mid = np.concatenate(mid_chunks)
    tr_iid = np.concatenate(iid_chunks)

    # Sort truth by measurement_id for fast vectorized lookup
    mid_order = np.argsort(tr_mid)
    tr_mid_s = tr_mid[mid_order]
    tr_iid_s = tr_iid[mid_order]

    # Eligible objects: >= 3 events in truth (observer x object, runs merged gap <= 10 frames)
    ev_order = np.lexsort((tr_frame, tr_iid, tr_obs))
    ef, eo, ei = tr_frame[ev_order], tr_obs[ev_order], tr_iid[ev_order]
    new_ev = np.r_[True, (eo[1:] != eo[:-1]) | (ei[1:] != ei[:-1]) | ((ef[1:] - ef[:-1]) > 10)]
    ev_starts = np.flatnonzero(new_ev)
    ev_iids = ei[ev_starts]
    u_iids, ev_counts = np.unique(ev_iids, return_counts=True)
    eligible_set = {int(u_iids[k]) for k in range(len(u_iids)) if ev_counts[k] >= 3}

    # Map each M2 tracklet to majority truth instance_id
    tracklets = chain["tracklets"]
    n_t = len(tracklets)
    tr_true_iid = np.full(n_t, -1, dtype=np.int64)
    tr_purities = np.zeros(n_t, dtype=np.float64)
    for i, tr in enumerate(tracklets):
        mids = np.asarray(tr["measurement_ids"], dtype=np.int64)
        pos = np.searchsorted(tr_mid_s, mids)
        matched = tr_iid_s[pos]
        u_vals, u_cnts = np.unique(matched, return_counts=True)
        best_k = int(np.argmax(u_cnts))
        best_cnt = int(u_cnts[best_k])
        tr_purities[i] = best_cnt / len(mids)
        if best_cnt * 2 > len(mids):
            tr_true_iid[i] = int(u_vals[best_k])

    # Assign group id per tracklet
    groups = chain["groups"]
    tr_group = np.full(n_t, -1, dtype=np.int64)
    for grp in groups:
        gid = int(grp["group_id"])
        for ti in grp["tracklet_indices"]:
            tr_group[int(ti)] = gid

    # Pairing precision & recall
    tp_prec = 0
    total_grouped_pairs = 0
    tp_rec = 0
    total_elig_same_pairs = 0
    for grp in groups:
        tidx = grp["tracklet_indices"]
        k = len(tidx)
        if k >= 2:
            total_grouped_pairs += k * (k - 1) // 2
            iids = [int(tr_true_iid[ti]) for ti in tidx]
            for a in range(k):
                if iids[a] < 0:
                    continue
                for b in range(a + 1, k):
                    if iids[a] == iids[b]:
                        tp_prec += 1
                        if iids[a] in eligible_set:
                            tp_rec += 1

    # Total true same-object pairs among tracklets belonging to eligible objects
    elig_counts: dict[int, int] = {}
    for ti in range(n_t):
        iid = int(tr_true_iid[ti])
        if iid in eligible_set:
            elig_counts[iid] = elig_counts.get(iid, 0) + 1
    for cnt in elig_counts.values():
        if cnt >= 2:
            total_elig_same_pairs += cnt * (cnt - 1) // 2

    pair_precision = (tp_prec / total_grouped_pairs) if total_grouped_pairs > 0 else None
    pair_recall = (tp_rec / total_elig_same_pairs) if total_elig_same_pairs > 0 else None

    # Found objects: eligible object matched by a group with >= 3 tracklets and strict majority
    found_best_group: dict[int, tuple[int, float, dict[str, Any]]] = {}
    for grp in groups:
        if grp["n_tracklets"] < 3 or grp["state"] is None:
            continue
        iids = [int(tr_true_iid[ti]) for ti in grp["tracklet_indices"]]
        counts: dict[int, int] = {}
        for iid in iids:
            if iid >= 0:
                counts[iid] = counts.get(iid, 0) + 1
        if not counts:
            continue
        top_iid, top_cnt = max(counts.items(), key=lambda kv: kv[1])
        if top_cnt * 2 > grp["n_tracklets"] and top_iid in eligible_set:
            red_chi2 = (grp["chi2"] / max(1, grp["dof"])) if grp["chi2"] is not None else 1e30
            prev = found_best_group.get(top_iid)
            if prev is None or (top_cnt, -red_chi2) > (prev[0], -prev[1]):
                found_best_group[top_iid] = (top_cnt, red_chi2, grp)

    reader = TrajectoryReader(trajectory_path)
    objects_out = []
    try:
        # Orbit errors for found objects
        for iid in sorted(found_best_group.keys()):
            _, _, grp = found_best_group[iid]
            obj_idx = id_to_obj_idx[iid]
            t_epoch = float(grp["t_epoch_s"])
            t_last = float(grp["t_last_s"])
            t_3h = t_last + 3.0 * 3600.0
            state_est = np.asarray(grp["state"], dtype=np.float64)
            r_est_mid, v_est_mid = state_est[:3], state_est[3:]
            r_est_3h_arr, _, _ = propagate_two_body(r_est_mid, v_est_mid, t_3h - t_epoch, mu=mu, compute_stm=False)
            r_est_3h = r_est_3h_arr[0]

            p_true_mid, v_true_mid = reader.sample(np.array([t_epoch]), np.array([obj_idx]))
            p_true_3h, _ = reader.sample(np.array([t_3h]), np.array([obj_idx]))
            r_true_mid, v_true_mid = p_true_mid[0], v_true_mid[0]
            r_true_3h = p_true_3h[0]

            el_est = orbital_elements(r_est_mid[None, :], v_est_mid[None, :], mu=mu)
            el_true = orbital_elements(r_true_mid[None, :], v_true_mid[None, :], mu=mu)

            pos_err_m = float(np.linalg.norm(r_est_mid - r_true_mid))
            vel_err_ms = float(np.linalg.norm(v_est_mid - v_true_mid))
            pos_3h_m = float(np.linalg.norm(r_est_3h - r_true_3h))

            a_e, a_t = float(el_est["a_m"][0]), float(el_true["a_m"][0])
            sma_err = abs(a_e - a_t) if (math.isfinite(a_e) and math.isfinite(a_t)) else None
            ecc_err = abs(float(el_est["e"][0]) - float(el_true["e"][0]))
            inc_err = abs(math.degrees(float(el_est["inc_rad"][0]) - float(el_true["inc_rad"][0])))
            raan_err = _wrap_deg_diff(float(el_est["raan_rad"][0]), float(el_true["raan_rad"][0]))
            arg_lat_err = _wrap_deg_diff(float(el_est["arg_lat_rad"][0]), float(el_true["arg_lat_rad"][0]))

            objects_out.append({
                "instance_id": int(iid),
                "group": int(grp["group_id"]),
                "n_tracklets": int(grp["n_tracklets"]),
                "observers": grp["observers"],
                "t_mid_s": t_epoch,
                "t_last_s": t_last,
                "pos_err_m": pos_err_m,
                "vel_err_m_s": vel_err_ms,
                "sma_err_m": sma_err,
                "ecc_err": ecc_err,
                "inc_err_deg": inc_err,
                "raan_err_deg": raan_err,
                "arg_lat_err_deg": arg_lat_err,
                "pos_3h_err_m": pos_3h_m,
            })

        # M3 evaluation per tracklet (true range from trajectory at t_ref)
        m3_rows = []
        valid_t_idx = [i for i in range(n_t) if tr_true_iid[i] >= 0]
        if valid_t_idx:
            t_refs = np.array([tracklets[i]["t_ref"] for i in valid_t_idx], dtype=np.float64)
            obj_indices = np.array([id_to_obj_idx[int(tr_true_iid[i])] for i in valid_t_idx], dtype=np.int64)
            obs_indices = np.array([n_objects + int(tracklets[i]["observer"]) for i in valid_t_idx], dtype=np.int64)
            p_obj, _ = reader.sample(t_refs, obj_indices)
            p_obs, _ = reader.sample(t_refs, obs_indices)
            true_ranges = np.linalg.norm(p_obj - p_obs, axis=1)
        else:
            true_ranges = np.empty(0, dtype=np.float64)

        for local_k, ti in enumerate(valid_t_idx):
            tr = tracklets[ti]
            rho_true = float(true_ranges[local_k])
            rhos = tr["candidate_rhos_m"]
            if rhos:
                best_rel_err = abs(float(rhos[0]) - rho_true) / rho_true
                min_rel_err = min(abs(float(r) - rho_true) / rho_true for r in rhos)
                within_10 = min_rel_err <= 0.10
            else:
                best_rel_err = None
                within_10 = False
            m3_rows.append({
                "arc_s": float(tr["arc_duration_s"]),
                "best_rel_range_err": best_rel_err,
                "any_within_10pct": bool(within_10),
                "n_candidates": int(tr["n_candidates"]),
                "range_constrained": bool(tr["range_constrained"]),
            })
    finally:
        reader.close()

    bins = [
        ("<1", 0.0, 1.0),
        ("1-5", 1.0, 5.0),
        ("5-20", 5.0, 20.0),
        ("20-60", 20.0, 60.0),
        (">60", 60.0, float("inf")),
    ]
    m3_summary = {}
    for label, lo, hi in bins:
        sub = [r for r in m3_rows if lo <= r["arc_s"] < hi]
        rel_errs = [r["best_rel_range_err"] for r in sub if r["best_rel_range_err"] is not None]
        rel_stats = _summary_stats(rel_errs)
        n_cands = [float(r["n_candidates"]) for r in sub]
        m3_summary[label] = {
            "count": int(len(sub)),
            "best_rel_range_err_median": rel_stats["median"],
            "best_rel_range_err_p85": rel_stats["p85"],
            "frac_any_within_10pct": (sum(1 for r in sub if r["any_within_10pct"]) / len(sub)) if sub else None,
            "frac_range_constrained": (sum(1 for r in sub if r["range_constrained"]) / len(sub)) if sub else None,
            "median_n_candidates": float(np.median(n_cands)) if n_cands else None,
        }

    err_keys = [
        "pos_err_m",
        "vel_err_m_s",
        "sma_err_m",
        "ecc_err",
        "inc_err_deg",
        "raan_err_deg",
        "arg_lat_err_deg",
        "pos_3h_err_m",
    ]
    orbit_errors_median = {}
    orbit_errors_p85 = {}
    for ek in err_keys:
        st = _summary_stats([o[ek] for o in objects_out])
        orbit_errors_median[ek] = st["median"]
        orbit_errors_p85[ek] = st["p85"]

    wall_s = dict(chain["wall_s"])
    wall_s["evaluate"] = time.perf_counter() - t_eval_start

    result = {
        "noise_arcsec": chain["noise_arcsec"],
        "hours": hours,
        "wall_s": wall_s,
        "tracklets": int(n_t),
        "m2_purity_mean": float(np.mean(tr_purities)) if n_t > 0 else None,
        "eligible": int(len(eligible_set)),
        "found": int(len(found_best_group)),
        "pair_precision": pair_precision,
        "pair_recall": pair_recall,
        "groups": int(len(groups)),
        "groups_ge3": int(sum(1 for g in groups if g["n_tracklets"] >= 3)),
        "orbit_errors_median": orbit_errors_median,
        "orbit_errors_p85": orbit_errors_p85,
        "m3_summary": m3_summary,
        "objects": objects_out,
    }
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(_sanitize_json(result), indent=2, allow_nan=False), encoding="utf-8")
    return result


def _print_compact_table(res: dict[str, Any]) -> None:
    med = res["orbit_errors_median"]
    p85 = res["orbit_errors_p85"]
    w = res["wall_s"]
    tot_w = w["M2"] + w["M3"] + w["M4"] + w["M5"]
    fmt = lambda v, spec=".2f": format(v, spec) if v is not None else "null"
    print(
        f"noise={res['noise_arcsec']:g}\" | hrs={res['hours']:g} | "
        f"trk={res['tracklets']} (pur={fmt(res['m2_purity_mean'], '.4f')}) | "
        f"found={res['found']}/{res['eligible']} | "
        f"prec={fmt(res['pair_precision'], '.4f')} rec={fmt(res['pair_recall'], '.4f')} | "
        f"pos_med={fmt(med['pos_err_m'], '.1f')}m p85={fmt(p85['pos_err_m'], '.1f')}m | "
        f"sma_med={fmt(med['sma_err_m'], '.1f')}m | "
        f"pos3h_med={fmt(med['pos_3h_err_m'], '.1f')}m | "
        f"wall={tot_w:.1f}s (M2={w['M2']:.1f} M3={w['M3']:.1f} M4={w['M4']:.1f} M5={w['M5']:.1f})"
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="M2->M3->M4->M5 angle-only OD feasibility prototype")
    ap.add_argument("--noise-arcsec", required=True, type=float)
    ap.add_argument("--hours", type=float, default=2.0)
    ap.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_DIR)
    ap.add_argument("--ideal-dir", type=Path, default=DEFAULT_IDEAL_DIR)
    ap.add_argument("--scenario", type=Path, default=DEFAULT_SCENARIO)
    ap.add_argument("--trajectory", type=Path, default=DEFAULT_TRAJECTORY)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    tag = _format_noise_tag(args.noise_arcsec)
    chain_path = args.output / f"chain-noise-{tag}.json"
    out_path = args.output / f"noise-{tag}.json"

    run_chain(
        ideal_dir=args.ideal_dir,
        scenario_path=args.scenario,
        trajectory_path=args.trajectory,
        noise_arcsec=args.noise_arcsec,
        hours=args.hours,
        chain_out_path=chain_path,
        seed=args.seed,
    )
    res = evaluate(
        chain_result_path=chain_path,
        eval_dir=args.ideal_dir,
        scenario_path=args.scenario,
        trajectory_path=args.trajectory,
        output_path=out_path,
    )
    _print_compact_table(res)


if __name__ == "__main__":
    main()
