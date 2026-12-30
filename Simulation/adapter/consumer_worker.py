"""Worker process for decoding capture packets and writing per-frame images."""
from __future__ import annotations

import json
from pathlib import Path
import struct
from typing import Any

import numpy as np
from PIL import Image

from adapter.spool import read_packet
from adapter.measurements import frame_rows


_SCENES: dict[str, Any] = {}


def _sensor_packet(meta, data, n_targets, scratch, compress_level, native) -> dict[str, Any]:
    """Sensor mode (V2-13): build the linear 16-bit image from a sensor packet; rgb.png is only a brightened preview."""
    from adapter.sensor_scene import PACKET_VERSION, SensorScene, read_planes
    if meta.get('packet_version') != PACKET_VERSION:
        raise ValueError(f'Sensor mode needs a runtime that writes version {PACKET_VERSION} packets (v10)')
    if native not in _SCENES:
        scenario = json.loads((Path(native).parent / 'scenario.json').read_text(encoding='utf-8'))
        _SCENES[native] = SensorScene.load(native, scenario)
    scene = _SCENES[native]
    out = scene.compose(meta, read_planes(meta, data))
    folder = scratch / f"{meta['capture_index']:09d}"
    folder.mkdir(parents=True, exist_ok=True)
    Image.fromarray(out['counts']).save(folder / 'sensor.png', compress_type=3)  # run lengths and Huffman codes only: noise has no repeats to search for
    Image.fromarray(scene.preview(out['counts'])).convert('RGB').save(folder / 'rgb.png', compress_level=compress_level)
    for name in ('mask', 'aux'):
        labels = out[name]
        image = np.stack([labels & 255, labels >> 8, np.zeros_like(labels)], axis=2).astype(np.uint8)
        Image.fromarray(image).save(folder / (name + '.png'), compress_level=compress_level)
    return {
        'meta': meta,
        'folder': str(folder),
        'counts': np.bincount(out['mask'].ravel(), minlength=n_targets + 1).tolist(),
        'potential': np.bincount(out['aux'].ravel(), minlength=n_targets + 1).tolist(),
        'rows': out['rows'],
        'sensor_labels': out['labels'],
    }


def process_packet(path: str | Path, n_targets: int, scratch_dir: str | Path, *, compress_level: int = 1,
                   sensor_native: str | None = None) -> dict[str, Any]:
    path = Path(path)
    blob = read_packet(path, budget_s=30.0)  # a fresh packet can be held briefly (antivirus/indexer) under load
    length = struct.unpack_from('<I', blob)[0]
    meta = json.loads(blob[4:4 + length])
    data = memoryview(blob)[4 + length:]
    if sensor_native is not None:
        return _sensor_packet(meta, data, n_targets, Path(scratch_dir), compress_level, sensor_native)
    if 'packet_version' in meta:
        raise ValueError(f"Sensor packet version {meta['packet_version']} but this run has no native/sensor.json")
    width, height = meta['width'], meta['height']
    pixels = width * height
    if len(data) != pixels * 8:
        raise ValueError('Incomplete native capture packet')
    rgb = data[:pixels * 4]
    mask = np.frombuffer(data[pixels * 4:pixels * 6], dtype='<u2')
    aux = np.frombuffer(data[pixels * 6:], dtype='<u2')
    if mask.max() > n_targets or aux.max() > n_targets:
        raise ValueError('Native mask contains undeclared ID')

    index = meta['capture_index']
    folder = Path(scratch_dir) / f'{index:09d}'
    folder.mkdir(parents=True, exist_ok=True)

    Image.frombytes('RGBA', (width, height), bytes(rgb), 'raw', 'BGRA').convert('RGB').save(
        folder / 'rgb.png', compress_level=compress_level
    )
    for name, labels in [('mask', mask), ('aux', aux)]:
        image = np.zeros((pixels, 3), dtype=np.uint8)
        image[:, 0] = labels & 255
        image[:, 1] = labels >> 8
        Image.fromarray(image.reshape(height, width, 3)).save(
            folder / (name + '.png'), compress_level=compress_level
        )

    counts = np.bincount(mask, minlength=n_targets + 1)
    potential = np.bincount(aux, minlength=n_targets + 1)
    rows = frame_rows(
        mask.reshape(height, width),
        aux.reshape(height, width),
        np.frombuffer(rgb, dtype=np.uint8).reshape(height, width, 4),
        n_targets,
    )

    return {
        'meta': meta,
        'folder': str(folder),
        'counts': counts.tolist(),
        'potential': potential.tolist(),
        'rows': rows,
    }
