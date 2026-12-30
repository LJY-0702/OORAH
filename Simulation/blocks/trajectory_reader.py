"""Vectorized reader for trajectory.bin (BSTTRJ02), no GMAT import needed.

Same cubic Hermite as adapter.trajectory.Trajectory.at, but evaluated for
arrays of times and selected entities at once.
"""
from pathlib import Path
import gc
import struct
import numpy as np

HEADER = struct.Struct('<8sIIQdd')


class TrajectoryReader:
    def __init__(self, path):
        path = Path(path); self.path = path
        with path.open('rb') as f:
            magic, version, self.n, self.count, self.step, self.duration = HEADER.unpack(f.read(HEADER.size))
        if magic != b'BSTTRJ02' or version != 2:
            raise ValueError('Unknown trajectory format')
        if path.stat().st_size != HEADER.size + self.count * self.n * 6 * 8:
            raise ValueError('Truncated trajectory')
        self.states = np.memmap(path, dtype='<f8', mode='r', offset=HEADER.size, shape=(self.count, self.n, 6))

    def close(self):
        """Drop the memory map so Windows releases the file (otherwise deleting its folder fails with WinError 32)."""
        self.states = None
        gc.collect()

    def sample(self, times, entities):
        """times: array (...); entities: int array broadcastable to times.

        Returns position (..., 3) and velocity (..., 3) in GCRF m, m/s.
        """
        t = np.asarray(times, dtype=float)
        if t.size and (t.min() < 0 or t.max() > self.duration + 1e-9):
            raise ValueError('Time outside trajectory')
        t, e = np.broadcast_arrays(t, np.asarray(entities))
        h = self.step
        i = np.minimum(self.count - 2, np.floor(t / h).astype(np.int64))
        u = ((t - i * h) / h)[..., None]
        a = np.asarray(self.states[i, e])
        b = np.asarray(self.states[i + 1, e])
        p0, v0, p1, v1 = a[..., :3], a[..., 3:], b[..., :3], b[..., 3:]
        p = (2*u**3 - 3*u*u + 1)*p0 + (u**3 - 2*u*u + u)*h*v0 + (-2*u**3 + 3*u*u)*p1 + (u**3 - u*u)*h*v1
        v = (6*u*u - 6*u)/h*p0 + (3*u*u - 4*u + 1)*v0 + (-6*u*u + 6*u)/h*p1 + (3*u*u - 2*u)*v1
        return p, v


def write_trajectory(path, states, step, duration):
    """Test helper: states (count, n, 6) float64."""
    states = np.ascontiguousarray(states, dtype='<f8')
    count, n, _ = states.shape
    with Path(path).open('wb') as f:
        f.write(HEADER.pack(b'BSTTRJ02', 2, n, count, step, duration))
        f.write(states.tobytes())
