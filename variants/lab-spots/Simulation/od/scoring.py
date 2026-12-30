"""Compare a catalogue with the truth. The only module of this package that may read truth; nothing here feeds back.

Definitions (07 section 3): a sighting (a pass) is one satellite seeing one object, with any of its cameras, without a gap of
more than data.PASS_GAP_S; an object is eligible when it has at least `min_sightings`. Where a camera states a limiting magnitude or a
Sun exclusion angle, only frames within these limits count. An eligible object is found when some orbit made from that many
passes has it as the strict majority of its tracklets; pieces of one pass count once. Pass rates are over all eligible objects:
one that is not found fails.
"""
from collections import Counter
import json
import math
from pathlib import Path

import numpy as np

from adapter.provenance import sha256_file
from blocks.ideal_geometry import Cameras, camera_rates, one_rate, sun_to_axis, usable
from blocks.trajectory_reader import TrajectoryReader
from od import data, orbit
from od.ideal import read_satellites

SCHEMA, CONFIG_SCHEMA = 'bastion.od-score/1', 'bastion.od-scoring/1'
TRUE_PATH_GAP_S = 0.35  # the true direction is interpolated over gaps up to this, or between neighbouring images
MATCH_ANGLE = math.radians(0.05)     # about two pixels of the 30 deg, 1024 pixel camera
PREDICTION_S = 3 * 3600.0


class Truth:
    """Which object every detection shows, and the true state of every object."""

    def __init__(self, folder, scenario, trajectory):
        self.satellite = read_satellites(scenario)            # of each camera
        scenario = json.loads(Path(scenario).read_text(encoding='utf-8'))
        self.rates = camera_rates(scenario).astype(float)     # of each camera; frame numbers count its own images
        self.index = {int(x['instance_id']): i for i, x in enumerate(scenario['objects'])}
        self.trajectory = trajectory
        limited = any(k in x.get('camera', {}) for x in scenario['observers'] for k in ('limiting_mag', 'sun_exclusion_deg'))
        parts = []
        for path in sorted(Path(folder).glob('l1-*.npz')):
            with np.load(path) as a, np.load(path.with_name(path.name.replace('l1-', 'truth-'))) as b:
                if not np.array_equal(a['measurement_id'], b['measurement_id']):
                    raise ValueError(f'{path.name}: rows differ from its truth file')
                parts.append((a['frame'].astype(np.int64), a['observer'].astype(np.int64), b['instance_id'].astype(np.int64),
                              orbit.direction(a['ra_rad'], a['dec_rad']),
                              b['apparent_mag'] if limited else np.zeros(len(a['frame']))))
        self.frame, self.observer, self.instance, self.u, mag = map(np.concatenate, zip(*parts))
        self.t = self.frame / self.rates[self.observer]
        self.counts = self._within_limits(scenario, mag) if limited else np.full(len(mag), True)
        self.rows = {}      # (observer, object) -> its rows in time order
        for i in np.argsort(self.t, kind='stable').tolist():
            self.rows.setdefault((int(self.observer[i]), int(self.instance[i])), []).append(i)
        self.rows = {key: np.array(i) for key, i in self.rows.items()}

    fps = property(lambda self: one_rate(self.rates))

    def _within_limits(self, scenario, mag):
        cams, t, first = Cameras(scenario['observers']), self.t, len(scenario['objects'])
        reader = TrajectoryReader(self.trajectory)
        try:
            sun, _ = reader.sample(t, np.full(len(t), first + cams.count))
            camera, _ = reader.sample(t, first + self.observer)
        finally:
            reader.close()
        return usable(cams, self.observer, mag, sun_to_axis(cams, t, self.observer, sun, camera))

    def shown(self, tracklet):
        """The object a tracklet shows, or None. Found from its directions alone, so it works for tracks of any computer.

        Each sample votes for the object that this observer saw closest to it at that time, if within MATCH_ANGLE
        (plus ten sigma); more than half of all samples must agree."""
        x, best, vote = tracklet, np.full(len(tracklet.t), np.inf), np.full(len(tracklet.t), -1)
        for (observer, instance), rows in self.rows.items():
            if observer != x.observer:
                continue
            t = self.t[rows]
            if t[0] > x.t_end or t[-1] < x.t_start:
                continue
            b = np.clip(np.searchsorted(t, x.t), 1, len(t) - 1) if len(t) > 1 else np.zeros(len(x.t), int)
            a = np.maximum(b - 1, 0)
            gap = t[b] - t[a]
            w = np.divide(x.t - t[a], gap, out=np.zeros(len(x.t)), where=gap > 0)
            u = (1 - w)[:, None] * self.u[rows[a]] + w[:, None] * self.u[rows[b]]
            u /= np.linalg.norm(u, axis=1)[:, None]
            near = (gap <= max(TRUE_PATH_GAP_S, 1.5 / self.rates[observer])) & (w > -1e-6) & (w < 1 + 1e-6)
            off = np.where(near, np.linalg.norm(u - x.u, axis=1), np.inf)
            closer = off < np.minimum(best, MATCH_ANGLE + 10 * x.sigma)
            best[closer], vote[closer] = off[closer], instance
        instance, _ = _majority(vote.tolist())
        return instance if instance != -1 else None

    def sightings(self, first_frame, end_frame):
        """Number of sightings of each object within the frames (one number, or one for each camera); frames outside the
        camera's limits do not count."""
        first, end = (np.broadcast_to(x, len(self.rates))[self.observer] for x in (first_frame, end_frame))
        keep = self.counts & (self.frame >= first) & (self.frame < end)
        t, satellite, i = self.t[keep], self.satellite[self.observer[keep]], self.instance[keep]
        order = np.lexsort((t, i, satellite))
        t, satellite, i = t[order], satellite[order], i[order]
        new = np.r_[True, (np.diff(satellite) != 0) | (np.diff(i) != 0) | data.new_pass(np.diff(t))][:len(t)]
        return Counter(i[new].tolist())

    def states(self, instance, times):
        reader = TrajectoryReader(self.trajectory)
        try:
            return reader.sample(np.asarray(times), np.array([self.index[k] for k in instance]))
        finally:
            reader.close()


def _majority(values):
    """(value, count) of the strict majority, or (None, 0)."""
    value, count = Counter(values).most_common(1)[0]
    return (value, count) if count * 2 > len(values) else (None, 0)


def _angle_deg(a, b):
    return abs((math.degrees(a - b) + 180.0) % 360.0 - 180.0)


def _errors(entry, r, v, r_later):
    """Errors of one catalogue orbit against the true state at its epoch and the position 3 h after its last sighting."""
    x = np.array(entry['state'])
    later, _, _ = orbit.propagate(x[:3], x[3:], entry['t_last_s'] + PREDICTION_S - entry['t_epoch_s'])
    a, b = ({k: float(e[0]) for k, e in orbit.elements(*s).items()} for s in ((x[:3], x[3:]), (r, v)))
    out = dict(pos_err_m=np.linalg.norm(x[:3] - r), vel_err_m_s=np.linalg.norm(x[3:] - v), sma_err_m=abs(a['a_m'] - b['a_m']),
               ecc_err=abs(a['e'] - b['e']), inc_err_deg=abs(math.degrees(a['inc_rad'] - b['inc_rad'])),
               raan_err_deg=_angle_deg(a['raan_rad'], b['raan_rad']), arg_lat_err_deg=_angle_deg(a['arg_lat_rad'], b['arg_lat_rad']),
               pos_3h_err_m=np.linalg.norm(later[0] - r_later))
    return {k: float(e) if math.isfinite(e) else None for k, e in out.items()}


def _same_object_pairs(shown, groups, wanted):
    """Pairs of tracklets of one object, for the objects in `wanted`: how many there are and how many were not joined."""
    total = Counter({i: n * (n - 1) // 2 for i, n in Counter(shown).items() if i in wanted})
    joined = Counter()
    for members in groups:
        for i, n in Counter(shown[m] for m in members).items():
            joined[i] += n * (n - 1) // 2
    missed = {i: total[i] - joined[i] for i in sorted(total) if total[i] > joined[i]}
    return dict(total=sum(total.values()), missed=sum(missed.values()),
                objects=[dict(instance_id=i, total=total[i], missed=n) for i, n in missed.items()])


def _summary(values, function):
    values = [x for x in values if x is not None]
    return float(function(values)) if values else None


def score(catalogue, tracklets, truth, config):
    """All numbers of the acceptance table in 07 section 3, as a JSON-ready dict."""
    if config.get('schema') != CONFIG_SCHEMA:
        raise ValueError(f'expected {CONFIG_SCHEMA}, got {config.get("schema")}')
    limits, targets, needed = config['limits'], config['targets'], config['min_sightings']
    entries = catalogue['orbits']
    groups = [e['tracklets'] for e in entries]
    if sorted(i for g in groups for i in g) != list(range(len(tracklets))):
        raise ValueError('the catalogue must hold every tracklet exactly once')
    first, end = (np.rint(t * truth.rates) for t in catalogue['provenance']['settings']['window_s'])
    sightings = truth.sightings(first, end)
    eligible = {i for i, n in sightings.items() if n >= needed}

    shown = [truth.shown(x) for x in tracklets]
    shown = [-1 - k if i is None else i for k, i in enumerate(shown)]     # an unmatched tracklet equals no other
    grouped = sum(len(g) * (len(g) - 1) // 2 for g in groups)
    correct = sum(n * (n - 1) // 2 for g in groups for n in Counter(shown[m] for m in g).values())

    best = {}       # object -> (tracklets of it, -reduced chi2, orbit)
    for e in entries:
        if e['state'] is None or data.count_passes([tracklets[m] for m in e['tracklets']]) < needed:
            continue
        i, n = _majority([shown[m] for m in e['tracklets']])
        rank = (n, -(e['chi2'] / e['dof'] if e['chi2'] is not None else math.inf))
        if i in eligible and (i not in best or rank > best[i][0]):
            best[i] = (rank, e)
    ids = sorted(best)
    found = [best[i][1] for i in ids]
    objects = []
    if ids:
        r, v = truth.states(ids, [e['t_epoch_s'] for e in found])
        later, _ = truth.states(ids, [e['t_last_s'] + PREDICTION_S for e in found])
        for k, (i, e) in enumerate(zip(ids, found)):
            errors = _errors(e, r[k], v[k], later[k])
            passed = {name: errors[name] is not None and errors[name] <= limit for name, limit in limits.items()}
            objects.append(dict(instance_id=i, orbit=entries.index(e), tracklets=len(e['tracklets']), passes=data.count_passes([tracklets[m] for m in e['tracklets']]), **errors,
                                failed=[name for name, ok in passed.items() if not ok]))

    count = len(eligible)
    rate = (lambda n: n / count) if count else (lambda n: None)
    result = dict(
        eligible=count, found=len(ids), found_rate=rate(len(ids)), not_found=sorted(eligible - set(ids)),
        pair_precision=correct / grouped if grouped else None,
        pairs=dict(eligible=_same_object_pairs(shown, groups, eligible),
                   ineligible=_same_object_pairs(shown, groups, set(sightings) - eligible)),
        orbit_pass=rate(sum(not x['failed'] for x in objects)),
        parameter_pass={name: rate(sum(name not in x['failed'] for x in objects)) for name in limits},
        error_median={name: _summary([x[name] for x in objects], np.median) for name in limits},
        error_p85={name: _summary([x[name] for x in objects], lambda x: np.percentile(x, 85)) for name in limits},
        limits=limits, limits_status=config.get('status'), objects=objects)
    met = {name: result[name] is not None and result[name] >= targets[name] for name in ('eligible', 'found_rate', 'pair_precision', 'orbit_pass')}
    met['parameter_pass'] = all(x is not None and x >= targets['parameter_pass'] for x in result['parameter_pass'].values())
    return dict(result, targets=targets, targets_met=met)


def check_world_record(truth, folder, window_s, needed):
    """Refuse a designed world whose own list of eligible objects differs from the one scored here.

    Worlds of version 1 and 2 merge gaps up to 10 frames, later ones and this module up to data.PASS_GAP_S. Where the two
    disagree, objects would leave or enter the denominator unnoticed. Other worlds, shorter windows and other minimum counts
    have no list to compare with. `folder`: <world>/measurements/ideal."""
    path = Path(folder).resolve().parents[1] / 'designed-world.json'
    if not path.is_file():
        return
    world = json.loads(path.read_text(encoding='utf-8')); cond = world['spec']['conditions']
    if tuple(window_s) != (0, cond['duration_s']) or needed != cond['eligible_min_events']:
        return
    recorded = {x['instance_id'] for x in world['objects'] if x['events'] >= needed}
    mine = {i for i, n in truth.sightings(0, np.rint(window_s[1] * truth.rates)).items() if n >= needed}
    if recorded != mine:
        gaps = sorted({(data.world_gap_frames(cond, x), data.pass_gap_frames(x)) for x in truth.rates.tolist()})
        raise ValueError(f'{path.parent.name}: the world and the scorer disagree on which objects are eligible: only in the world {sorted(recorded - mine)}, only here {sorted(mine - recorded)}. '
                         f'The world merges gaps up to {", ".join(str(a) for a, _ in gaps)} frames, the scorer up to {", ".join(str(b) for _, b in gaps)}; this world cannot be scored')


def check_inputs(catalogue, run, folder, scenario):
    """Refuse tracks or truth that do not belong to the catalogue."""
    if sha256_file(Path(run) / catalogue['tracks']['file']) != catalogue['tracks']['sha256']:
        raise ValueError(f'{catalogue["tracks"]["file"]} is not the file this catalogue refers to')
    recorded = {x['file']: x['sha256'] for x in data.world_inputs(catalogue['provenance'])}
    images = catalogue['provenance']['settings'].get('source') == 'images'      # then the ideal angles were no input
    for path in (*(() if images else sorted(Path(folder).glob('l1-*.npz'))), Path(scenario)):
        if recorded.pop(path.name, None) != sha256_file(path):
            raise ValueError(f'{path.name} is not the file this catalogue was made from')
    missing = [name for name in recorded if name.startswith('l1-')]
    if missing:
        raise ValueError(f'measurement files missing here: {missing}')
