"""Truth columns for measurement table and ideal layer.

Pure numpy vectorized calculations for target-observer-sun geometric and radiometric truth.

Simplifications (inference):
- Cylindrical Earth shadow: Earth shadow is modeled as an infinite cylinder of radius R_EARTH_M
  along the Sun-Earth axis without umbra/penumbra taper.
- Sun-target distance fixed to 1 AU (ignoring +/-1.7% seasonal orbital eccentricity).
- No specular reflection (diffuse Lambertian sphere only). Sunlight reflected by the Earth is off unless earth_albedo
  is given (blocks/earthshine.py).
"""

from __future__ import annotations

import numpy as np

from blocks.earthshine import earth_term

# 來源：arXiv 2603.21859 第 3.1 節 Eq. 4、5，m☉ 引 Willmer 2018
R_EARTH_M = 6378137.0
M_SUN = -26.77


def truth_columns(
    obs_pos: np.ndarray,
    obs_vel: np.ndarray,
    tgt_pos: np.ndarray,
    tgt_vel: np.ndarray,
    sun_pos: np.ndarray,
    size_m: np.ndarray,
    albedo: np.ndarray,
    earth_albedo: float | None = None,
) -> dict[str, np.ndarray]:
    """Compute truth geometric and photometric columns.

    Inputs:
        obs_pos: (N, 3) observer position in GCRF (m)
        obs_vel: (N, 3) observer velocity in GCRF (m/s)
        tgt_pos: (N, 3) target position in GCRF (m)
        tgt_vel: (N, 3) target velocity in GCRF (m/s)
        sun_pos: (N, 3) or (3,) Sun position in GCRF (m)
        size_m:  (N,) or scalar target characteristic diameter (m)
        albedo:  (N,) or scalar geometric albedo (0-1)
        earth_albedo: None = sunlight only; a number adds the light reflected by an Earth of this albedo

    Returns:
        dict with keys:
            phase_angle_rad:      (N,) float64
            in_eclipse:           (N,) bool
            sun_angle_rad:        (N,) float64
            earth_limb_angle_rad: (N,) float64
            angular_rate_rad_s:   (N,) float64
            apparent_mag:         (N,) float64
            size_m:               (N,) float64
            direct_mag:           (N,) float64, only with earth_albedo: apparent_mag without the Earth's light
    """
    obs_pos = np.asarray(obs_pos, dtype=np.float64)
    obs_vel = np.asarray(obs_vel, dtype=np.float64)
    tgt_pos = np.asarray(tgt_pos, dtype=np.float64)
    tgt_vel = np.asarray(tgt_vel, dtype=np.float64)
    sun_pos = np.asarray(sun_pos, dtype=np.float64)
    size_m = np.asarray(size_m, dtype=np.float64)
    albedo = np.asarray(albedo, dtype=np.float64)

    n = tgt_pos.shape[0] if tgt_pos.ndim > 1 else 1

    if size_m.ndim == 0:
        size_m = np.broadcast_to(size_m, (n,))
    if albedo.ndim == 0:
        albedo = np.broadcast_to(albedo, (n,))
    if sun_pos.shape != tgt_pos.shape:
        sun_pos = np.broadcast_to(sun_pos, tgt_pos.shape)
    if obs_pos.shape != tgt_pos.shape:
        obs_pos = np.broadcast_to(obs_pos, tgt_pos.shape)
    if obs_vel.shape != tgt_pos.shape:
        obs_vel = np.broadcast_to(obs_vel, tgt_pos.shape)
    if tgt_vel.shape != tgt_pos.shape:
        tgt_vel = np.broadcast_to(tgt_vel, tgt_pos.shape)

    # 1. phase_angle_rad: 目標看太陽與看觀測者兩個方向的夾角
    to_sun = sun_pos - tgt_pos
    to_obs = obs_pos - tgt_pos
    d_ts = np.linalg.norm(to_sun, axis=-1)
    d_to = np.linalg.norm(to_obs, axis=-1)
    denom_phase = d_ts * d_to
    with np.errstate(divide="ignore", invalid="ignore"):
        cos_phase = np.where(
            denom_phase > 0.0,
            np.sum(to_sun * to_obs, axis=-1) / denom_phase,
            1.0,
        )
    cos_phase = np.clip(cos_phase, -1.0, 1.0)
    phase_angle_rad = np.arccos(cos_phase)

    # 2. in_eclipse: 圓柱地影（p · s_hat < 0 且 到地日軸距離 < R_EARTH_M）
    d_sun = np.linalg.norm(sun_pos, axis=-1, keepdims=True)
    with np.errstate(divide="ignore", invalid="ignore"):
        shat = np.where(d_sun > 0.0, sun_pos / d_sun, 0.0)
    along = np.sum(tgt_pos * shat, axis=-1)
    perp_vec = tgt_pos - along[..., None] * shat
    perp_dist = np.linalg.norm(perp_vec, axis=-1)
    in_eclipse = (along < 0.0) & (perp_dist < R_EARTH_M)

    # 3. sun_angle_rad: 視線（觀測者→目標）與「觀測者→太陽」的夾角
    los = tgt_pos - obs_pos
    r = np.linalg.norm(los, axis=-1)
    obs_to_sun = sun_pos - obs_pos
    d_os = np.linalg.norm(obs_to_sun, axis=-1)
    denom_sun = r * d_os
    with np.errstate(divide="ignore", invalid="ignore"):
        cos_sun = np.where(
            denom_sun > 0.0,
            np.sum(los * obs_to_sun, axis=-1) / denom_sun,
            1.0,
        )
    cos_sun = np.clip(cos_sun, -1.0, 1.0)
    sun_angle_rad = np.arccos(cos_sun)

    # 4. earth_limb_angle_rad: 視線與地心方向夾角減 asin(R / ||觀測者位置||)
    d_obs = np.linalg.norm(obs_pos, axis=-1)
    dot_oc = -np.sum(los * obs_pos, axis=-1)
    denom_oc = r * d_obs
    with np.errstate(divide="ignore", invalid="ignore"):
        cos_oc = np.where(denom_oc > 0.0, dot_oc / denom_oc, 1.0)
        sin_limb = np.where(d_obs > 0.0, R_EARTH_M / d_obs, 1.0)
    cos_oc = np.clip(cos_oc, -1.0, 1.0)
    theta = np.arccos(cos_oc)
    sin_limb = np.clip(sin_limb, -1.0, 1.0)
    earth_limb_angle_rad = theta - np.arcsin(sin_limb)

    # 5. angular_rate_rad_s: ||dv - (dv · l_hat) l_hat|| / range
    with np.errstate(divide="ignore", invalid="ignore"):
        lhat = np.where(r[..., None] > 0.0, los / r[..., None], 0.0)
    dv = tgt_vel - obs_vel
    dv_dot_l = np.sum(dv * lhat, axis=-1, keepdims=True)
    dv_perp = dv - dv_dot_l * lhat
    norm_dv_perp = np.linalg.norm(dv_perp, axis=-1)
    with np.errstate(divide="ignore", invalid="ignore"):
        angular_rate_rad_s = np.where(r > 0.0, norm_dv_perp / r, 0.0)

    # 6. apparent_mag: 漫反射球模型；地影中為 NaN
    phi = phase_angle_rad
    f_phi = (2.0 / (3.0 * np.pi * np.pi)) * (
        (np.pi - phi) * np.cos(phi) + np.sin(phi)
    )
    def magnitude(shape):
        area_term = albedo * np.pi * ((size_m / 2.0) ** 2) * shape
        with np.errstate(divide="ignore", invalid="ignore"):
            valid = (
                (~in_eclipse)
                & (area_term > 0.0)
                & (r > 0.0)
                & np.isfinite(area_term)
                & np.isfinite(r)
            )
            mag = np.full_like(r, np.nan, dtype=np.float64)
            mag[valid] = (
                M_SUN
                - 2.5 * np.log10(area_term[valid])
                + 5.0 * np.log10(r[valid])
            )
        return mag

    apparent_mag = magnitude(f_phi)
    extra = {}
    if earth_albedo is not None:
        lit = np.flatnonzero(~in_eclipse & np.isfinite(size_m) & np.isfinite(albedo))
        f_earth = np.zeros_like(f_phi)
        f_earth[lit] = earth_term(tgt_pos[lit], obs_pos[lit], sun_pos[lit], earth_albedo)
        extra["direct_mag"] = apparent_mag
        apparent_mag = magnitude(f_phi + f_earth)

    return {
        "phase_angle_rad": phase_angle_rad,
        "in_eclipse": in_eclipse.astype(bool),
        "sun_angle_rad": sun_angle_rad,
        "earth_limb_angle_rad": earth_limb_angle_rad,
        "angular_rate_rad_s": angular_rate_rad_s,
        "apparent_mag": apparent_mag,
        "size_m": np.asarray(size_m, dtype=np.float64),
        **extra,
    }
