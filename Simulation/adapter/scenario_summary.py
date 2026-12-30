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
            'camera_profile': dict, a list of dicts in a world of different cameras, or None,
            'target_physical': dict or None,
        }
    """
    # ── 1. camera_profile ────────────────────────────────────────────────────
    camera_profile: dict[str, Any] | list[dict[str, Any]] | None = None
    folder = Path(__file__).resolve().parents[1] / "contracts" / "camera-profiles"
    names = sorted({(o.get("camera") or {}).get("profile") or "" for o in scenario.get("observers", [])} - {""})
    profiles = [json.loads(p.read_text(encoding="utf-8")) for p in (folder / f"{n}.json" for n in names) if p.exists()]
    if profiles:
        camera_profile = profiles[0] if len(names) == 1 else profiles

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
