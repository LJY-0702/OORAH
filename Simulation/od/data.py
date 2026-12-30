"""What the models exchange, and the two versioned files: tracks (crosses the phone-laptop cable) and catalogue.

Units: s since the scenario epoch, m, m/s, rad; geocentric inertial axes (GCRF). The byte layout is in 02.
None of these types has room for a truth value or for the id of an object or measurement.
"""
from dataclasses import dataclass
import json
import math
from pathlib import Path
import struct
import zlib

import numpy as np

TRACKS_MAGIC, TRACKS_VERSION = b'BSTODTRK', 2
CATALOGUE_SCHEMA = 'bastion.od-catalogue/1'
PASS_GAP_S = 10.0       # one pass: one satellite sees one object without a longer gap than this, whatever the image rate (07 section 3)
_ROUNDING = 1e-6        # s or frames: times are frame numbers divided by a rate, so a gap of exactly PASS_GAP_S can come out slightly longer
_HEADER = struct.Struct('<8sII4Q')        # magic, version, CRC-32 of all bytes after it; tracklets, samples, candidates, bytes of metadata
_CHECKED_FROM = 16
_UPPER = np.triu_indices(6)


def pass_gap_frames(fps):
    """Largest difference between two frame (or image) numbers of the same pass, at this many per second."""
    return math.floor(PASS_GAP_S * fps + _ROUNDING)


def world_gap_frames(conditions, fps):
    """The same for the events of a designed world. Its first two versions state 10 frames and keep them, so that they can be made
    again; later ones state seconds, which must be those of a pass."""
    if 'event_merge_gap_frames' in conditions:
        return conditions['event_merge_gap_frames']
    if conditions['event_merge_gap_s'] != PASS_GAP_S:
        raise ValueError(f'the world merges gaps up to {conditions["event_merge_gap_s"]} s, a pass allows {PASS_GAP_S:g} s')
    return pass_gap_frames(fps)


class WrongVersion(ValueError):
    """A tracks file of an older or newer format; `newer`: this program is the old one."""

    def __init__(self, message, newer):
        super().__init__(message)
        self.newer = newer


@dataclass(frozen=True, eq=False)
class Measurements:
    """Detections of any number of cameras (N rows, any order). An observer is one camera, whatever it is mounted on."""
    t: np.ndarray           # (N,)
    observer: np.ndarray    # (N,) integer
    u: np.ndarray           # (N, 3) unit vector from observer to target
    sigma: np.ndarray       # (N,) standard deviation per tangent axis


@dataclass(frozen=True, eq=False)
class ObserverStates:
    """Observer states every `step` seconds from t = 0, cubic Hermite between them."""
    step: float
    states: np.ndarray      # (nodes, observers, 6)
    satellite: np.ndarray | None = None     # (observers,) number of the satellite that carries the camera; None: each camera has its own
    pos_sigma: np.ndarray | None = None     # (observers,) m, standard deviation of the position per axis; None: exact

    def at(self, t, observer):
        """Position and velocity (N, 3) of observer (N,) at time t (N,)."""
        t, observer, h = np.asarray(t, float), np.asarray(observer), self.step
        nodes, count = self.states.shape[:2]
        if t.size and (t.min() < 0 or t.max() > (nodes - 1) * h + 1e-9 or observer.min() < 0 or observer.max() >= count):
            raise ValueError('time or observer outside the observer states')
        i = np.minimum(nodes - 2, np.floor(t / h).astype(np.int64))
        s = ((t - i * h) / h)[..., None]
        a, b = self.states[i, observer], self.states[i + 1, observer]
        p0, v0, p1, v1 = a[..., :3], a[..., 3:], b[..., :3], b[..., 3:]
        return ((2*s**3 - 3*s*s + 1)*p0 + (s**3 - 2*s*s + s)*h*v0 + (-2*s**3 + 3*s*s)*p1 + (s**3 - s*s)*h*v1,
                (6*s*s - 6*s)/h*p0 + (3*s*s - 4*s + 1)*v0 + (-6*s*s + 6*s)/h*p1 + (3*s*s - 2*s)*v1)


@dataclass(frozen=True, eq=False)
class Tracklet:
    """M2 result: one target crossing one camera, thinned to at most 40 samples."""
    observer: int
    n_detections: int       # before thinning
    t_start: float          # first and last detection
    t_end: float
    t: np.ndarray           # (n,) increasing
    u: np.ndarray           # (n, 3)
    sigma: np.ndarray       # (n,)
    pos: np.ndarray         # (n, 3) observer
    vel: np.ndarray         # (n, 3) observer
    satellite: int          # carries the camera `observer`; two cameras of one satellite share this number
    pos_sigma: np.ndarray   # (n,) m, standard deviation of pos per axis


@dataclass(frozen=True, eq=False)
class Candidates:
    """M3 result for one tracklet: orbits that fit it, best first; possibly none."""
    t_ref: float            # time of the states, equal to one of the samples
    states: np.ndarray      # (k, 6)
    covs: np.ndarray        # (k, 6, 6)
    chi2: np.ndarray        # (k,)


@dataclass(frozen=True, eq=False)
class Fit:
    t_epoch: float
    state: np.ndarray       # (6,)
    cov: np.ndarray         # (6, 6)
    chi2: float


@dataclass(frozen=True, eq=False)
class Group:
    """M4 result: tracklets (positions in the input list) of one object; fit is None when no orbit is known."""
    tracklets: tuple
    fit: Fit | None


def need_exact_positions(tracklets):
    """M3 to M5 take the observer positions as exact. An error of theirs is nearly the same during one pass, so it is no noise that
    could be added to that of each sample. Until they handle it, refuse it instead of ignoring it."""
    if any(x.pos_sigma.any() for x in tracklets):
        raise ValueError('observer positions with an error (pos_sigma > 0) are not supported yet')


def new_pass(gap_s):
    """Whether what is seen after this gap (s) is another pass."""
    return gap_s > PASS_GAP_S + _ROUNDING


def count_spans(spans):
    """Passes of one object, from (satellite, first time, last time) of each stretch in which a camera saw it. Cameras of one
    satellite see it on the same occasion, so together they make one pass."""
    passes, last = 0, {}
    for satellite, start, end in sorted(spans):
        if satellite not in last or new_pass(start - last[satellite]):
            passes += 1
        last[satellite] = max(end, last.get(satellite, end))
    return passes


def count_passes(tracklets):
    """In how many passes these tracklets of one object were made. Pieces of one pass count once."""
    return count_spans((x.satellite, x.t_start, x.t_end) for x in tracklets)


def canonical_order(tracklets):
    """Indices that sort tracklets by start time, observer and first direction, whatever order they arrive in."""
    return sorted(range(len(tracklets)), key=lambda i: (tracklets[i].t_start, tracklets[i].observer, *tracklets[i].u[0].tolist()))


def pack_cov(cov):
    """The 21 numbers of the upper triangle, row by row."""
    return cov[..., _UPPER[0], _UPPER[1]]


def unpack_cov(upper):
    upper = np.asarray(upper)
    cov = np.empty((*upper.shape[:-1], 6, 6))
    cov[..., _UPPER[0], _UPPER[1]] = upper
    cov[..., _UPPER[1], _UPPER[0]] = upper
    return cov


def write_tracks(path, tracklets, candidates, meta):
    """meta: JSON-ready dict, at least `provenance` (see 02)."""
    Path(path).write_bytes(pack_tracks(tracklets, candidates, meta))


def pack_tracks(tracklets, candidates, meta):
    """The bytes of a tracks file."""
    counts = np.array([[x.observer, x.satellite, x.n_detections, len(x.t), len(c.chi2), 0] for x, c in zip(tracklets, candidates, strict=True)], '<i4')
    spans = np.array([[x.t_start, x.t_end, c.t_ref] for x, c in zip(tracklets, candidates)], '<f8')
    samples = [np.column_stack([x.t, x.u, x.sigma, x.pos, x.vel, x.pos_sigma]) for x in tracklets]
    orbits = [np.column_stack([c.states, c.chi2, pack_cov(c.covs)]) for c in candidates if len(c.chi2)]
    blob = json.dumps(meta, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    sizes = len(tracklets), sum(map(len, samples)), sum(map(len, orbits)), len(blob)
    body = b''.join([counts.tobytes(), spans.tobytes(), *(block.astype('<f8').tobytes() for block in (*samples, *orbits)), blob])
    crc = zlib.crc32(body, zlib.crc32(_HEADER.pack(TRACKS_MAGIC, TRACKS_VERSION, 0, *sizes)[_CHECKED_FROM:]))
    return _HEADER.pack(TRACKS_MAGIC, TRACKS_VERSION, crc, *sizes) + body


def read_tracks(path):
    """Returns tracklets, candidates (same length) and meta. Raises ValueError for anything but a valid file of this version."""
    return unpack_tracks(Path(path).read_bytes(), path)


def unpack_tracks(raw, path='tracks'):
    """The same from the bytes of a file; path: only for the messages."""
    if len(raw) < _HEADER.size:
        raise ValueError(f'{path}: not a tracks file')
    magic, version, crc, n, n_samples, n_orbits, n_meta = _HEADER.unpack_from(raw)
    if magic != TRACKS_MAGIC:
        raise ValueError(f'{path}: not a tracks file')
    if version != TRACKS_VERSION:
        raise WrongVersion(f'{path}: a tracks file of version {version}; this program reads version {TRACKS_VERSION}. ' +
                           ('Make it again from the measurements (tools/run_od.py), on a phone with the current app' if version < TRACKS_VERSION else 'Update this program'), newer=version > TRACKS_VERSION)
    if len(raw) != _HEADER.size + 24 * n + 24 * n + 96 * n_samples + 224 * n_orbits + n_meta:
        raise ValueError(f'{path}: wrong length, the file is incomplete')
    if zlib.crc32(raw[_CHECKED_FROM:]) != crc:
        raise ValueError(f'{path}: checksum differs, the file is damaged')
    at = _HEADER.size

    def take(rows, columns, kind):
        nonlocal at
        block = np.frombuffer(raw, kind, rows * columns, at).reshape(rows, columns)
        at += block.nbytes
        return block

    counts, spans = take(n, 6, '<i4'), take(n, 3, '<f8')
    samples, orbits = take(n_samples, 12, '<f8'), take(n_orbits, 28, '<f8')
    if (counts < 0).any() or counts[:, 5].any() or (counts[:, 3] < 2).any() or counts[:, 3].sum() != n_samples or counts[:, 4].sum() != n_orbits:
        raise ValueError(f'{path}: counts do not add up')
    if not all(np.isfinite(x).all() for x in (spans, samples, orbits)):
        raise ValueError(f'{path}: contains numbers that are not finite')
    tracklets, candidates = [], []
    s = c = 0
    for (observer, satellite, n_detections, ns, nc, _), (t_start, t_end, t_ref) in zip(counts.tolist(), spans.tolist()):
        x, y = samples[s:s + ns], orbits[c:c + nc]
        s, c = s + ns, c + nc
        tracklets.append(Tracklet(observer, n_detections, t_start, t_end, x[:, 0].copy(), x[:, 1:4].copy(), x[:, 4].copy(),
                                  x[:, 5:8].copy(), x[:, 8:11].copy(), satellite, x[:, 11].copy()))
        candidates.append(Candidates(t_ref, y[:, :6].copy(), unpack_cov(y[:, 7:]), y[:, 6].copy()))
        wrong = _problem(tracklets[-1], candidates[-1])
        if wrong:
            raise ValueError(f'{path}: tracklet {len(tracklets) - 1}: {wrong}')
    return tracklets, candidates, json.loads(raw[at:])


def _problem(x, c):
    """What cannot be right in a tracklet and its candidates, or None."""
    height, speed = np.linalg.norm(x.pos, axis=1), np.linalg.norm(x.vel, axis=1)
    rules = {
        'negative observer': x.observer >= 0,
        'fewer detections than samples': x.n_detections >= len(x.t),
        'sigma must be > 0': (x.sigma > 0).all(),
        'position error must be >= 0': (x.pos_sigma >= 0).all(),
        'times must increase': (np.diff(x.t) > 0).all(),
        'samples outside the first and last detection': x.t_start <= x.t[0] and x.t[-1] <= x.t_end,
        'directions must be unit vectors': (np.abs(np.linalg.norm(x.u, axis=1) - 1) < 1e-9).all(),
        'observer below the ground or beyond 1e9 m': ((height > 6.3e6) & (height < 1e9)).all(),
        'observer faster than 20 km/s': (speed < 2e4).all(),
        'reference time is not a sample': (x.t == c.t_ref).any(),
        'chi2 must be >= 0, best first': (c.chi2 >= 0).all() and (np.diff(c.chi2) >= 0).all(),
    }
    return next((text for text, ok in rules.items() if not ok), None)


def world_inputs(provenance):
    """The files that describe the simulated world; for joined tracks the parts agree on them."""
    return provenance['sources'][0]['inputs'] if 'sources' in provenance else provenance['inputs']


def write_catalogue(path, orbits, provenance, tracks):
    """tracks: {file, sha256} of the tracks file whose positions the orbits refer to."""
    content = dict(schema=CATALOGUE_SCHEMA, provenance=provenance, tracks=tracks, orbits=orbits)
    Path(path).write_text(json.dumps(content, ensure_ascii=False, indent=1, allow_nan=False), encoding='utf-8')


def read_catalogue(path):
    content = json.loads(Path(path).read_text(encoding='utf-8'))
    if content.get('schema') != CATALOGUE_SCHEMA:
        raise ValueError(f'{path}: expected {CATALOGUE_SCHEMA}, got {content.get("schema")}')
    return content
