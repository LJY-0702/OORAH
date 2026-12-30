"""The file between M1 and M2: light spots found in images, as directions with the uncertainty M1 gives each of them.

bastion.od-detections/1, an npz: t (s), observer, u (N, 3), sigma (rad per axis), meta (JSON text; fields: 02 section 5).
`meta.rate_hz` is the rate at which images were taken: M2 counts missing images with it.
"""
import json
import os
from pathlib import Path

import numpy as np

from od.data import Measurements

SCHEMA = 'bastion.od-detections/1'


def write(path, z, meta):
    """Sorted by observer, time and direction, so the file does not depend on the order in which images were processed."""
    k = np.lexsort((z.u[:, 2], z.u[:, 1], z.u[:, 0], z.t, z.observer))
    text = json.dumps(dict(meta, schema=SCHEMA), ensure_ascii=False, sort_keys=True, allow_nan=False)
    save(path, t=z.t[k], observer=z.observer[k], u=z.u[k], sigma=z.sigma[k], meta=np.array(text))


def save(path, **arrays):
    """An npz that is either complete or absent."""
    path = Path(path)
    part = path.with_name(path.name + '.tmp')
    with part.open('wb') as f:
        np.savez_compressed(f, **arrays)
    os.replace(part, path)


def read(path, observers=None):
    """(Measurements, meta); observers: only these, None = all."""
    with np.load(path) as a:
        if 'meta' not in a.files:
            raise ValueError(f'{path}: not a detections file')
        meta = json.loads(str(a['meta']))
        if meta.get('schema') != SCHEMA:
            raise ValueError(f'{path}: expected {SCHEMA}, got {meta.get("schema")}')
        z = Measurements(a['t'], a['observer'].astype(np.int64), a['u'], a['sigma'])
    if not len(z.t) == len(z.observer) == len(z.u) == len(z.sigma) or not all(np.isfinite(x).all() for x in (z.t, z.u, z.sigma)) or not (z.sigma > 0).all():
        raise ValueError(f'{path}: columns do not fit together')
    if observers is not None:
        keep = np.isin(z.observer, observers)
        z = Measurements(z.t[keep], z.observer[keep], z.u[keep], z.sigma[keep])
    return z, meta
