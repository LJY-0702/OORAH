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


def process_packet(path: str | Path, n_targets: int, scratch_dir: str | Path, *, compress_level: int = 1) -> dict[str, Any]:
    path = Path(path)
    blob = read_packet(path, budget_s=30.0)  # a fresh packet can be held briefly (antivirus/indexer) under load
    length = struct.unpack_from('<I', blob)[0]
    meta = json.loads(blob[4:4 + length])
    data = memoryview(blob)[4 + length:]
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
