"""Realism error injection blocks for L1 measurements (T13).

Provides 6 RealismBlock subclasses:
  - ObserverPosition: believed observer position offset within [min, max] meters
  - Attitude: small angle body/camera pointing rotation (pitch, yaw, roll)
  - AngleNoise: Gaussian line-of-sight tangential angular noise
  - Timestamp: Gaussian observation timestamp jitter
  - MissedDetection: drops true detections with configurable probability
  - FalseAlarm: Poisson false alarm photons across all cameras and frames
"""
from __future__ import annotations

import math
from typing import Any
import numpy as np

from blocks.base import RealismBlock

ARCSEC_TO_RAD = math.pi / (180.0 * 3600.0)


def validate_errors_config(cfg: Any) -> dict[str, Any]:
    """Manually validate errors config keys, types, and value bounds."""
    if not isinstance(cfg, dict):
        raise ValueError(f"Errors config must be a dict, got {type(cfg).__name__}")

    expected_top = {
        "schema",
        "seed",
        "angle_noise",
        "missed_detection",
        "false_alarm",
        "timestamp",
        "observer_position",
        "attitude",
    }
    actual_top = set(cfg.keys())
    if actual_top != expected_top:
        extra = actual_top - expected_top
        missing = expected_top - actual_top
        raise ValueError(f"Errors config keys mismatch: extra={extra}, missing={missing}")

    if cfg["schema"] != "bastion.errors/1":
        raise ValueError(f"Invalid schema: expected 'bastion.errors/1', got {cfg['schema']!r}")

    if not isinstance(cfg["seed"], int) or isinstance(cfg["seed"], bool) or cfg["seed"] < 0:
        raise ValueError(f"Invalid seed: expected non-negative int, got {cfg['seed']!r}")

    def _check_sub(name: str, req_fields: dict[str, tuple[type, float | None, float | None] | None]) -> None:
        sub = cfg[name]
        if not isinstance(sub, dict):
            raise ValueError(f"{name} must be a dict, got {type(sub).__name__}")
        if set(sub.keys()) != set(req_fields.keys()):
            raise ValueError(f"{name} keys mismatch: {set(sub.keys())} vs {set(req_fields.keys())}")
        if not isinstance(sub["enabled"], bool):
            raise ValueError(f"{name}['enabled'] must be bool, got {type(sub['enabled']).__name__}")
        for k, spec in req_fields.items():
            if k == "enabled" or spec is None:
                continue
            _, min_v, max_v = spec
            val = sub[k]
            if not isinstance(val, (int, float)) or isinstance(val, bool):
                raise ValueError(f"{name}['{k}'] must be a number, got {val!r}")
            if min_v is not None and val < min_v:
                raise ValueError(f"{name}['{k}']={val} < minimum {min_v}")
            if max_v is not None and val > max_v:
                raise ValueError(f"{name}['{k}']={val} > maximum {max_v}")

    _check_sub("angle_noise", {"enabled": None, "sigma_arcsec": (float, 0.0, None)})
    _check_sub("missed_detection", {"enabled": None, "probability": (float, 0.0, 1.0)})
    _check_sub("false_alarm", {"enabled": None, "mean_per_frame": (float, 0.0, None)})
    _check_sub("timestamp", {"enabled": None, "sigma_s": (float, 0.0, None)})
    _check_sub(
        "observer_position",
        {"enabled": None, "residual_min_m": (float, 0.0, None), "residual_max_m": (float, 0.0, None)},
    )
    if cfg["observer_position"]["residual_min_m"] > cfg["observer_position"]["residual_max_m"]:
        raise ValueError("residual_min_m cannot be greater than residual_max_m")

    _check_sub(
        "attitude",
        {
            "enabled": None,
            "pitch_arcsec": (float, 0.0, None),
            "yaw_arcsec": (float, 0.0, None),
            "roll_arcsec": (float, 0.0, None),
        },
    )

    return cfg


class ObserverPosition(RealismBlock):
    name = "observer_position"

    def __init__(self, residual_min_m: float, residual_max_m: float):
        self.residual_min_m = float(residual_min_m)
        self.residual_max_m = float(residual_max_m)

    def run(self, data: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        n = len(data["obs_pos_m"])
        if n == 0 or self.residual_max_m <= 0.0:
            return data
        rng = ctx["rng"]
        r_min = self.residual_min_m
        r_max = self.residual_max_m
        n_obs = int(ctx["n_observers"])

        # 每個觀測者抽一個初始殘差向量（長度均勻在 [min, max]、方向均勻）
        u_dirs = rng.normal(size=(n_obs, 3))
        u_dirs /= np.linalg.norm(u_dirs, axis=-1, keepdims=True)
        r_lens = rng.uniform(r_min, r_max, size=(n_obs, 1))
        base_residuals = u_dirs * r_lens

        # 隨時間做小幅隨機漂移
        drift_rates = rng.normal(0.0, 1e-4, size=(n_obs, 3))

        obs_idx = data["observer"]
        t = data["t"]

        v_base = base_residuals[obs_idx]
        v_drift = drift_rates[obs_idx] * t[:, None]
        v_total = v_base + v_drift

        lens = np.linalg.norm(v_total, axis=-1, keepdims=True)
        zero_lens = (lens < 1e-12).ravel()
        if np.any(zero_lens):
            lens[zero_lens] = 1.0
            v_total[zero_lens] = np.array([1.0, 0.0, 0.0])
        # 每列的殘差長度都夾在 [min, max]
        clamped_lens = np.clip(lens, r_min, r_max)
        residuals = v_total * (clamped_lens / lens)

        data["obs_pos_m"] = data["obs_pos_m"] + residuals
        return data


class Attitude(RealismBlock):
    name = "attitude"

    def __init__(self, pitch_arcsec: float, yaw_arcsec: float, roll_arcsec: float):
        self.pitch_arcsec = float(pitch_arcsec)
        self.yaw_arcsec = float(yaw_arcsec)
        self.roll_arcsec = float(roll_arcsec)
        self.sig_pitch = self.pitch_arcsec * ARCSEC_TO_RAD
        self.sig_yaw = self.yaw_arcsec * ARCSEC_TO_RAD
        self.sig_roll = self.roll_arcsec * ARCSEC_TO_RAD

    def run(self, data: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        n = len(data["los"])
        if n == 0 or (self.sig_pitch <= 0.0 and self.sig_yaw <= 0.0 and self.sig_roll <= 0.0):
            return data
        rng = ctx["rng"]

        # 相機姿態與相機軸（世界座標）：x 軸 pitch、y 軸 yaw、z 軸 roll（視軸）
        Rwc, _ = ctx["cameras"].pose(data["t"], data["observer"])
        ax = Rwc[..., :, 0]
        ay = Rwc[..., :, 1]
        az = Rwc[..., :, 2]

        theta_x = rng.normal(0.0, self.sig_pitch, size=(n, 1))
        theta_y = rng.normal(0.0, self.sig_yaw, size=(n, 1))
        theta_z = rng.normal(0.0, self.sig_roll, size=(n, 1))

        omega = theta_x * ax + theta_y * ay + theta_z * az
        new_los = data["los"] + np.cross(omega, data["los"])
        data["los"] = new_los / np.linalg.norm(new_los, axis=-1, keepdims=True)
        return data


class AngleNoise(RealismBlock):
    name = "angle_noise"

    def __init__(self, sigma_arcsec: float):
        self.sigma_arcsec = float(sigma_arcsec)
        self.sigma_rad = self.sigma_arcsec * ARCSEC_TO_RAD

    def run(self, data: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        los = data["los"]
        n = len(los)
        if n == 0 or self.sigma_rad <= 0.0:
            return data
        rng = ctx["rng"]

        # 在 los 的兩個正交切向各加 N(0, σ)，再正規化
        ref = np.zeros_like(los)
        near_pole = np.abs(los[:, 2]) >= 0.9
        ref[~near_pole, 2] = 1.0
        ref[near_pole, 0] = 1.0
        e1 = np.cross(ref, los)
        e1 /= np.linalg.norm(e1, axis=-1, keepdims=True)
        e2 = np.cross(los, e1)
        e2 /= np.linalg.norm(e2, axis=-1, keepdims=True)

        n1 = rng.normal(0.0, self.sigma_rad, size=(n, 1))
        n2 = rng.normal(0.0, self.sigma_rad, size=(n, 1))
        new_los = los + n1 * e1 + n2 * e2
        data["los"] = new_los / np.linalg.norm(new_los, axis=-1, keepdims=True)
        return data


class Timestamp(RealismBlock):
    name = "timestamp"

    def __init__(self, sigma_s: float):
        self.sigma_s = float(sigma_s)

    def run(self, data: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        if self.sigma_s <= 0.0 or len(data["t"]) == 0:
            return data
        rng = ctx["rng"]
        dt = rng.normal(0.0, self.sigma_s, size=len(data["t"]))
        data["t"] = data["t"] + dt
        return data


class MissedDetection(RealismBlock):
    name = "missed_detection"

    def __init__(self, probability: float):
        self.probability = float(probability)

    def run(self, data: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        p = self.probability
        n = len(data["frame"])
        if n == 0 or p <= 0.0:
            return data
        rng = ctx["rng"]
        is_fa = data["is_false_alarm"]
        true_idx = np.flatnonzero(~is_fa)
        if len(true_idx) == 0:
            return data

        # 真實列以 probability 丟掉
        dropped = rng.uniform(0.0, 1.0, size=len(true_idx)) < p
        keep = np.ones(n, dtype=bool)
        keep[true_idx[dropped]] = False

        for k in list(data.keys()):
            data[k] = data[k][keep]
        return data


class FalseAlarm(RealismBlock):
    name = "false_alarm"

    def __init__(self, mean_per_frame: float):
        self.mean_per_frame = float(mean_per_frame)

    def run(self, data: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
        if self.mean_per_frame <= 0.0:
            return data
        rng = ctx["rng"]
        n_obs = int(ctx["n_observers"])
        total_frames = int(ctx["total_frames"])
        fps = float(ctx["fps"])
        width = float(ctx["width"])
        height = float(ctx["height"])
        fx = float(ctx["fx"])
        fy = float(ctx.get("fy", fx))

        # 對每個觀測者、每個影格 0..total_frames-1 抽 Poisson(mean)
        counts = rng.poisson(lam=self.mean_per_frame, size=(n_obs, total_frames))
        total_fa = int(np.sum(counts))
        if total_fa == 0:
            return data

        obs_grid, frame_grid = np.meshgrid(np.arange(n_obs), np.arange(total_frames), indexing="ij")
        fa_obs = np.repeat(obs_grid.ravel(), counts.ravel()).astype(np.int64)
        fa_frame = np.repeat(frame_grid.ravel(), counts.ravel()).astype(np.int64)
        fa_t = fa_frame / fps

        # 每個假警報的像素 (u,v) 在影像內均勻
        fa_u = rng.uniform(0.0, width, size=total_fa)
        fa_v = rng.uniform(0.0, height, size=total_fa)

        # 用該觀測者在 t=frame/fps 的相機姿態轉成 los
        d_cam = np.stack(
            [
                (fa_u - width / 2.0) / fx,
                (fa_v - height / 2.0) / fy,
                np.ones(total_fa, dtype=np.float64),
            ],
            axis=-1,
        )

        Rwc, _ = ctx["cameras"].pose(fa_t, fa_obs)
        d_world = np.einsum("nij,nj->ni", Rwc, d_cam)
        fa_los = d_world / np.linalg.norm(d_world, axis=-1, keepdims=True)

        fa_obs_pos_m = ctx["observer_position_fn"](fa_t, fa_obs)
        fa_instance_id = np.full(total_fa, -1, dtype=np.int64)
        fa_source_row = np.full(total_fa, -1, dtype=np.int64)
        fa_is_false_alarm = np.ones(total_fa, dtype=bool)

        data["t"] = np.concatenate([data["t"], fa_t])
        data["frame"] = np.concatenate([data["frame"], fa_frame])
        data["observer"] = np.concatenate([data["observer"], fa_obs])
        data["los"] = np.concatenate([data["los"], fa_los])
        data["obs_pos_m"] = np.concatenate([data["obs_pos_m"], fa_obs_pos_m])
        data["instance_id"] = np.concatenate([data["instance_id"], fa_instance_id])
        data["source_row"] = np.concatenate([data["source_row"], fa_source_row])
        data["is_false_alarm"] = np.concatenate([data["is_false_alarm"], fa_is_false_alarm])
        return data


def chain_from_config(cfg: dict[str, Any]) -> list[RealismBlock]:
    """依固定順序 observer_position, attitude, angle_noise, timestamp, missed_detection, false_alarm 回傳 enabled 區塊。"""
    chain: list[RealismBlock] = []
    if cfg.get("observer_position", {}).get("enabled", False):
        sub = cfg["observer_position"]
        chain.append(ObserverPosition(sub["residual_min_m"], sub["residual_max_m"]))
    if cfg.get("attitude", {}).get("enabled", False):
        sub = cfg["attitude"]
        chain.append(Attitude(sub["pitch_arcsec"], sub["yaw_arcsec"], sub["roll_arcsec"]))
    if cfg.get("angle_noise", {}).get("enabled", False):
        sub = cfg["angle_noise"]
        chain.append(AngleNoise(sub["sigma_arcsec"]))
    if cfg.get("timestamp", {}).get("enabled", False):
        sub = cfg["timestamp"]
        chain.append(Timestamp(sub["sigma_s"]))
    if cfg.get("missed_detection", {}).get("enabled", False):
        sub = cfg["missed_detection"]
        chain.append(MissedDetection(sub["probability"]))
    if cfg.get("false_alarm", {}).get("enabled", False):
        sub = cfg["false_alarm"]
        chain.append(FalseAlarm(sub["mean_per_frame"]))
    return chain
