"""Physical summary extractor for BASTION scenarios (T11)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np


def physical_summary(scenario: dict) -> dict[str, Any]:
    """Extract camera profile and target physical properties summary.

    Parameters
    ----------
    scenario : dict
        A loaded scenario dictionary conforming to bastion.scenario.

    Returns
    -------
    dict
        {
            'camera_profile': dict or None,
            'target_physical': dict or None,
        }
    """
    # ── 1. camera_profile ────────────────────────────────────────────────────
    camera_profile: dict[str, Any] | None = None
    observers = scenario.get("observers", [])
    if observers and isinstance(observers, list):
        first_obs = observers[0]
        if isinstance(first_obs, dict):
            cam = first_obs.get("camera", {})
            if isinstance(cam, dict):
                profile_name = cam.get("profile")
                if profile_name:
                    profiles_dir = (
                        Path(__file__).resolve().parents[1]
                        / "contracts"
                        / "camera-profiles"
                    )
                    prof_path = profiles_dir / f"{profile_name}.json"
                    if prof_path.exists():
                        camera_profile = json.loads(
                            prof_path.read_text(encoding="utf-8")
                        )

    # ── 2. target_physical ───────────────────────────────────────────────────
    target_physical: dict[str, Any] | None = None
    objects = scenario.get("objects", [])
    valid_objs = [
        obj for obj in objects if isinstance(obj, dict) and obj.get("size_m") is not None
    ]

    if valid_objs:
        sizes = np.array(
            [float(obj["size_m"]) for obj in valid_objs], dtype=float
        )
        albedos = np.array(
            [float(obj["albedo"]) for obj in valid_objs if "albedo" in obj],
            dtype=float,
        )
        target_physical = {
            "size_m": {
                "min": float(np.min(sizes)),
                "max": float(np.max(sizes)),
                "median": float(np.median(sizes)),
            },
            "albedo": {
                "min": float(np.min(albedos)),
                "max": float(np.max(albedos)),
                "median": float(np.median(albedos)),
            },
            "count": len(valid_objs),
        }

    return {
        "camera_profile": camera_profile,
        "target_physical": target_physical,
    }
