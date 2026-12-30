"""Run configuration loader and validator (bastion.run-config/1)."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Windows allows at most 61 processes in one ProcessPoolExecutor; more raises ValueError.
MAX_WORKER_PROCESSES = 60

DEFAULT_STORAGE: dict[str, Any] = {
    "mode": "m1_subset",
    "full_event_fraction": 0.02,
    "min_full_events": 3,
    "seed": 0,
    "png_compress_level": 6,
}


DEFAULT_CONSUMER: dict[str, Any] = {
    "workers": None,
    "max_in_flight": 32,
    "checkpoint_interval_s": 60,
}

DEFAULT_CONFIG: dict[str, Any] = {
    "schema": "bastion.run-config/1",
    "trigger": {
        "source": "oracle_mask",
        "min_visible_pixels": 1,
        "pad_frames": 5,
        "min_lit_frames": 2,
    },
    "unclear": {
        "enabled": False,
        "min_brightness": None,
        "min_pixels": None,
    },
    "storage": copy.deepcopy(DEFAULT_STORAGE),
    "consumer": copy.deepcopy(DEFAULT_CONSUMER),
}


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_strict_num(val: Any) -> bool:
    return (isinstance(val, (int, float)) and not isinstance(val, bool)) and math.isfinite(val)


def validate_config(cfg: dict[str, Any]) -> None:
    if not isinstance(cfg, dict):
        raise ValueError("Config root must be a dictionary")

    allowed_root = {"schema", "trigger", "unclear", "storage", "consumer"}
    if set(cfg.keys()) - {"sensor"} != allowed_root:
        raise ValueError(f"Config root keys must be {allowed_root}, got {set(cfg.keys())}")

    if "sensor" in cfg:  # optional (V2-13); absent means version 1 output
        sensor = cfg["sensor"]
        if not isinstance(sensor, dict) or not isinstance(sensor.get("enabled"), bool):
            raise ValueError("'sensor' must be a dictionary with a boolean 'enabled'")
        from adapter.sensor_model import settings
        settings(sensor)

    if cfg.get("schema") != "bastion.run-config/1":
        raise ValueError(f"Invalid schema: expected 'bastion.run-config/1', got {cfg.get('schema')!r}")

    # Validate trigger
    trig = cfg.get("trigger")
    if not isinstance(trig, dict):
        raise ValueError("'trigger' must be a dictionary")
    allowed_trig = {"source", "min_visible_pixels", "pad_frames", "min_lit_frames"}
    if set(trig.keys()) != allowed_trig:
        raise ValueError(f"'trigger' keys must be {allowed_trig}, got {set(trig.keys())}")

    if trig.get("source") != "oracle_mask":
        raise ValueError(f"trigger.source must be 'oracle_mask', got {trig.get('source')!r}")

    mvp = trig.get("min_visible_pixels")
    if not _is_strict_int(mvp) or mvp < 1:
        raise ValueError(f"trigger.min_visible_pixels must be integer >= 1, got {mvp!r}")

    pad = trig.get("pad_frames")
    if not _is_strict_int(pad) or pad < 0:
        raise ValueError(f"trigger.pad_frames must be integer >= 0, got {pad!r}")

    mlf = trig.get("min_lit_frames")
    if not _is_strict_int(mlf) or mlf < 1:
        raise ValueError(f"trigger.min_lit_frames must be integer >= 1, got {mlf!r}")

    # Validate unclear
    unc = cfg.get("unclear")
    if not isinstance(unc, dict):
        raise ValueError("'unclear' must be a dictionary")
    allowed_unc = {"enabled", "min_brightness", "min_pixels"}
    if set(unc.keys()) != allowed_unc:
        raise ValueError(f"'unclear' keys must be {allowed_unc}, got {set(unc.keys())}")

    enabled = unc.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError(f"unclear.enabled must be a boolean, got {type(enabled)}")

    mb = unc.get("min_brightness")
    if mb is not None:
        if not _is_strict_num(mb) or mb < 0:
            raise ValueError(f"unclear.min_brightness must be number >= 0 or None, got {mb!r}")

    mp = unc.get("min_pixels")
    if mp is not None:
        if not _is_strict_int(mp) or mp < 1:
            raise ValueError(f"unclear.min_pixels must be integer >= 1 or None, got {mp!r}")

    if enabled:
        if mb is None and mp is None:
            raise ValueError("unclear is enabled but both min_brightness and min_pixels are None")

    # Validate storage
    storage = cfg.get("storage")
    if not isinstance(storage, dict):
        raise ValueError("'storage' must be a dictionary")
    required_storage = {"mode", "full_event_fraction", "min_full_events", "seed"}
    optional_storage = {"png_compress_level"}
    keys = set(storage.keys())
    if not required_storage <= keys or not keys <= required_storage | optional_storage:
        raise ValueError(f"'storage' keys must be {required_storage} plus optional {optional_storage}, got {keys}")

    if "png_compress_level" in storage:
        level = storage["png_compress_level"]
        if not _is_strict_int(level) or not (0 <= level <= 9):
            raise ValueError(f"storage.png_compress_level must be integer in [0, 9], got {level!r}")

    mode = storage.get("mode")
    if mode not in ("m1_subset", "full"):
        raise ValueError(f"storage.mode must be 'm1_subset' or 'full', got {mode!r}")

    fef = storage.get("full_event_fraction")
    if not _is_strict_num(fef) or not (0.0 <= fef <= 1.0):
        raise ValueError(f"storage.full_event_fraction must be number in [0, 1], got {fef!r}")

    mfe = storage.get("min_full_events")
    if not _is_strict_int(mfe) or mfe < 0:
        raise ValueError(f"storage.min_full_events must be integer >= 0, got {mfe!r}")

    seed = storage.get("seed")
    if not _is_strict_int(seed):
        raise ValueError(f"storage.seed must be integer, got {seed!r}")

    # Validate consumer
    consumer = cfg.get("consumer")
    if not isinstance(consumer, dict):
        raise ValueError("'consumer' must be a dictionary")
    allowed_consumer = {"workers", "max_in_flight", "checkpoint_interval_s"}
    if set(consumer.keys()) != allowed_consumer:
        raise ValueError(f"'consumer' keys must be {allowed_consumer}, got {set(consumer.keys())}")

    workers = consumer.get("workers")
    if workers is not None:
        if not _is_strict_int(workers) or workers < 0:
            raise ValueError(f"consumer.workers must be integer >= 0 or None, got {workers!r}")

    mif = consumer.get("max_in_flight")
    if not _is_strict_int(mif) or mif < 1:
        raise ValueError(f"consumer.max_in_flight must be integer >= 1, got {mif!r}")

    cis = consumer.get("checkpoint_interval_s")
    if not _is_strict_num(cis) or cis <= 0:
        raise ValueError(f"consumer.checkpoint_interval_s must be number > 0, got {cis!r}")


def load_run_config(
    path: str | Path | None = None,
    overrides: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str | None]:
    if path is None:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        sha256 = None
    else:
        file_path = Path(path)
        content = file_path.read_bytes()
        sha256 = hashlib.sha256(content).hexdigest()
        try:
            cfg = json.loads(content.decode("utf-8"))
        except Exception as err:
            raise ValueError(f"Failed to parse config file as JSON: {err}") from err

        if isinstance(cfg, dict):
            if "storage" not in cfg:
                cfg["storage"] = copy.deepcopy(DEFAULT_STORAGE)
            if "consumer" not in cfg:
                cfg["consumer"] = copy.deepcopy(DEFAULT_CONSUMER)
            elif isinstance(cfg["consumer"], dict):
                if "checkpoint_interval_s" not in cfg["consumer"]:
                    cfg["consumer"]["checkpoint_interval_s"] = 60

    if overrides:
        for key, val in overrides.items():
            if val is None:
                continue
            parts = key.split(".")
            curr = cfg
            for p in parts[:-1]:
                if not isinstance(curr, dict) or p not in curr:
                    raise ValueError(f"Unknown config key in override: {key}")
                curr = curr[p]
            if not isinstance(curr, dict) or parts[-1] not in curr:
                raise ValueError(f"Unknown config key in override: {key}")
            curr[parts[-1]] = val

    validate_config(cfg)
    return cfg, sha256


def main():
    parser = argparse.ArgumentParser(description="Load and validate run configuration.")
    parser.add_argument("path", help="Path to run-config JSON file")
    args = parser.parse_args()
    cfg, _ = load_run_config(args.path)
    print(json.dumps(cfg, indent=2))


if __name__ == "__main__":
    main()
