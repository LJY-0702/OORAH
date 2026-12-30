"""Passage part of tools/verify_image_geometry.py (V2-16): every passage of every target through every camera, against the records of the run.

Theory says for every frame whether the target must, may or cannot have pixels:
  v1      its 3D model, projected here, covers the centre of an image pixel ("must": also when moved by up to SLACK_PX in any
          direction; Unreal's pictures were found to differ from this projection by 0.001 to 0.002 px)
  sensor  its light spot reaches the image and it is in sunlight
  both    it is not behind the Earth; within AIRLESS_M of the horizon nothing is demanded, because the drawn Earth is made of flat triangles
The records are the rows of the measurement table. A frame that must have pixels and has none needs a cause for that target in that frame:
  filtered  it lies in a recording that the orbit filter deleted, with all its rows
  hidden    the table has the target in that frame without pixels of its own, or a nearer body lies in front of it
Anything else has no cause, and the run does not pass.
"""
import math
import numpy as np

SLACK_PX, AIRLESS_M, MOST_ROWS, SPOT_SIGMA = .01, 5000.0, 400000, 5.0
CAUSES = ('filtered', 'hidden', 'unexplained')


def flagged_seconds(theory, total, reach_px, width_m):
    """(second, observer, target) in which the target could touch the image: angle from the axis against the most it can change in 1 s."""
    n, m = theory.n, theory.m; seconds = math.ceil(total/theory.fps); step = max(1, int(3e6//max(1, m*n))); corner = np.arctan(np.hypot(*theory.size.T)/2/theory.f); rate = np.linalg.norm(theory.rate, axis=1); found = []
    for at in range(0, seconds, step):
        t = np.minimum(np.arange(at, min(seconds, at + step) + 1, dtype=float), theory.duration); shape = (len(t), n + m); tt, e = np.broadcast_to(t[:, None], shape), np.broadcast_to(np.arange(n + m), shape); p, v = theory.position(tt, e), theory.speed(tt, e)
        q, eye = theory.camera(np.broadcast_to(t[:, None], (len(t), m)), np.broadcast_to(np.arange(m), (len(t), m))); axis = theory.turn(q, np.broadcast_to([0.0, 0, 1], (len(t), m, 3))); d = p[:, None, :n] - eye[:, :, None]; far = np.linalg.norm(d, axis=-1)
        angle = np.arccos(np.clip(np.einsum('tmnk,tmk->tmn', d, axis)/far, -1, 1)); move = np.linalg.norm(v[:, None, :n] - v[:, n:, None], axis=-1) + 12.5 + width_m/2; change = np.where(move < far, np.arcsin(np.minimum(1, move/far)), math.pi)
        near = angle <= corner[None, :, None] + change + rate[None, :, None] + reach_px/theory.f[None, :, None]; k = np.argwhere(near[:-1] | near[1:]); k[:, 0] += at; found.append(k)
    return np.concatenate(found) if found else np.zeros((0, 3), int)


def rejected_windows(run):
    """Deleted recordings of every observer: (first frame, last frame or None when the run did not store it)."""
    out = {}
    for e in (run.capture.get('orbit_usable_filter') or {}).get('rejected_events', []):
        if e.get('observer_id') in run.ids:
            out.setdefault(run.ids.index(e['observer_id']), []).append((e['first_frame'], e['last_frame']) if 'first_frame' in e else (e['first_visible_world_frame'], None))
    return out


def in_rejected(frames, may, windows, pad):
    """Which of these frames lie in a deleted recording, and which of those are backed only by a pre-T05 entry whose end is inferred.
    Runs before T05 stored only the first visible frame: such a recording counts for this target only if its own theory shows it in
    that frame, and lasts while its visible frames follow within `pad`."""
    exact = np.zeros(len(frames), bool); approx = np.zeros(len(frames), bool)
    for first, last in windows:
        if last is None:
            k = np.searchsorted(may, first)
            if k == len(may) or may[k] != first:
                continue
            last = first
            while k + 1 < len(may) and may[k + 1] - last <= pad:
                k += 1; last = may[k]
            approx |= (frames >= first) & (frames <= last)
        else:
            exact |= (frames >= first) & (frames <= last)
    return exact | approx, approx & ~exact


def in_front(run, frame, m, n):
    """Does a nearer target or satellite cover the middle of this one?"""
    th = run.theory; count = th.n + th.m; others = np.array([i for i in range(count) if i not in (n, th.n + m)]); t = np.array([frame/th.fps]); q, eye = th.camera(t, np.array([m])); d = th.position(np.repeat(t, len(others)), others) - eye[0]; mine = th.position(t, np.array([n]))[0] - eye[0]
    far, own = np.linalg.norm(d, axis=1), np.linalg.norm(mine); radius = np.array([run.world['motion'][i]['radius_m'] if i < len(run.world['motion']) else 0 for i in others]); away = np.linalg.norm(np.cross(d, mine/own), axis=1); return bool(((far < own) & (d @ mine > 0) & (away < radius)).any())


def expect(run, u, v, width, streak_u, streak_v, clear, open_, m):
    """(must, may) for sensor images; for v1 the frames in which the model has to be projected."""
    size = run.theory.size[m]; w, h = size[:, 0], size[:, 1]
    if run.sensor is None:
        x, y = np.clip(np.floor(u), 0, w - 1) + .5, np.clip(np.floor(v), 0, h - 1) + .5; touch = np.hypot(u - x, v - y) <= width/2 + 2*SLACK_PX; return clear, open_ & touch
    spot = SPOT_SIGMA*run.sensor['sigma']; su, sv = np.abs(streak_u)/2, np.abs(streak_v)/2; inside = lambda grow_u, grow_v: (u + grow_u > 0) & (u - grow_u < w) & (v + grow_v > 0) & (v - grow_v < h)  # noqa: E731
    solid = np.where(width >= run.sensor['hand_over_px'][0], -width/2, spot - .2); return clear & inside(solid, solid), open_ & inside(spot + su + width/2 + .2, spot + sv + width/2 + .2)


def scan(run, progress, presence):
    """Passages and, for every frame in them that may show the target, whether it must."""
    th = run.theory; size_m = run.farthest(); reach = 2.0 if run.sensor is None else SPOT_SIGMA*run.sensor['sigma'] + 2; seconds = flagged_seconds(th, run.total, reach, size_m); seconds = seconds[np.lexsort((seconds[:, 0], seconds[:, 2], seconds[:, 1]))]
    pair = seconds[:, 1]*th.n + seconds[:, 2]; cut = np.flatnonzero(np.r_[True, pair[1:] != pair[:-1]]) if len(pair) else np.zeros(0, int); ends = np.r_[cut[1:], len(pair)]; per = max(1, math.ceil(th.fps)); out, wanted = [], []; i = 0
    while i < len(cut):
        j = i + 1
        while j < len(cut) and (ends[j] - cut[i])*per < MOST_ROWS:
            j += 1
        part = seconds[cut[i]:ends[j - 1]]; f = np.ceil(part[:, :1]*th.fps - 1e-9).astype(np.int64) + np.arange(per); ok = (f < (part[:, :1] + 1)*th.fps - 1e-9) & (f < run.total); m, n = (np.broadcast_to(part[:, a:a + 1], f.shape)[ok] for a in (1, 2)); f = f[ok]; t = f/th.fps; i = j
        u, v, _, far = th.view(t, m, n); width = size_m[n]/far*th.f[m]; half = run.sensor['exposure_s']/2 if run.sensor else 0; du = dv = np.zeros(len(f))
        if half:
            a, b = th.view(t - half, m, n), th.view(t + half, m, n); du, dv = np.nan_to_num(b[0] - a[0]), np.nan_to_num(b[1] - a[1])
        near = th.outside(u, v, m) <= width/2 + np.hypot(du, dv)/2 + reach; f, m, n, t, u, v, width, du, dv = (x[near] for x in (f, m, n, t, u, v, width, du, dv)); radius = size_m[n]/2
        earth, shade = th.dark(t, m, n, radius + AIRLESS_M); earth_edge, _ = th.dark(t, m, n, -radius); _, shade_edge = th.dark(t, m, n, -1.0); _, shade = th.dark(t, m, n, 1.0) if run.sensor else (0, np.zeros(len(f), bool)); shade_edge = shade_edge & (run.sensor is not None)
        must, may = expect(run, u, v, width, du, dv, ~earth_edge & ~shade_edge, ~earth & ~shade, m); centre = th.outside(u, v, m) == 0; start = np.flatnonzero(np.r_[True, (m[1:] != m[:-1]) | (n[1:] != n[:-1]) | (f[1:] != f[:-1] + 1)]) if len(f) else np.zeros(0, int)
        for a, b in zip(start, np.r_[start[1:], len(f)]):
            s = slice(a, b); c = np.flatnonzero(centre[s]); hidden = (earth | shade)[s]; row = dict(observer=int(m[a]), target=int(n[a]), first=int(f[a]), last=int(f[b - 1]), centre=(int(f[a + c[0]]), int(f[a + c[-1]])) if len(c) else None, behind_earth=bool(earth[s].all()), dark=bool(hidden.all()), widest_px=float(width[s].max()),
                                                                                                clear=None if not len(c) else (int(f[a + c[~(earth_edge | shade_edge)[s][c]][0]]), int(f[a + c[~(earth_edge | shade_edge)[s][c]][-1]])) if (~(earth_edge | shade_edge)[s][c]).any() else None)
            k = np.flatnonzero(may[s]) + a; row.update(may=f[k], must=must[k]); out.append(row); wanted += [(int(f[x]), row['observer'], row['target']) for x in k] if run.sensor is None else []
        if progress:
            progress('找出所有通過', i, len(cut))
    if run.sensor is None and wanted:  # ask the 3D model, pixel by pixel
        drawn = np.array(presence(wanted), int); at = 0
        for row in out:
            k = drawn[at:at + len(row['may'])]; at += len(k); row['modelled'] = bool((k >= 0).all()); row['must'] = row['must'] & (k == 2) if row['modelled'] else np.zeros(len(k), bool); row['may'], row['must'] = row['may'][k != 0], row['must'][k != 0]
    return out


def compare(run, rows):
    """Add to every passage what the records show and why something is missing. Returns the frames that show a target theory excludes."""
    t = run.table; key = t['observer'].astype(np.int64)*(run.theory.n + 1) + t['target']; order = np.lexsort((t['frame'], key)); key, frame, has = key[order], t['frame'][order], t['pixels'][order] > 0; windows = rejected_windows(run); allowed, stray = {}, []

    def records(m, n):
        a, b = np.searchsorted(key, m*(run.theory.n + 1) + n + 1), np.searchsorted(key, m*(run.theory.n + 1) + n + 1, 'right'); return np.unique(frame[a:b][has[a:b]]), np.unique(frame[a:b][~has[a:b]])
    for row in rows:
        m, n = row['observer'], row['target']; seen, blank = records(m, n); mine = seen[(seen >= row['first'] - 1) & (seen <= row['last'] + 1)]; must = row['may'][row['must']]; allowed.setdefault((m, n), []).append(row['may']); lost = must[~np.isin(must, mine)]; cause = np.full(len(lost), 'unexplained', object)
        inferred_count = 0
        if len(lost):
            cut, inferred = in_rejected(lost, row['may'], windows.get(m, []), run.pad); cause[cut] = 'filtered'; inferred_count = int((cut & inferred).sum()); behind = np.isin(lost, blank) & ~cut
            for i in np.flatnonzero(~cut & ~behind):
                behind[i] = in_front(run, int(lost[i]), m, n)
            cause[behind] = 'hidden'
        row.update(seen=mine, lost=lost, cause=cause, filtered_inferred=inferred_count)
        if len(mine):
            row['result'] = 'seen'
        elif len(lost):
            row['result'] = 'unexplained' if (cause == 'unexplained').any() else 'filtered' if (cause == 'filtered').all() else 'hidden' if (cause == 'hidden').all() else 'filtered'
        elif len(row['may']):
            row['result'] = 'no_model' if run.sensor is None and not row['modelled'] else 'borderline'
        else:
            row['result'] = 'behind_earth' if row['behind_earth'] else 'dark' if row['dark'] else 'too_small'
    for value in np.unique(key[has]):
        m, n = divmod(int(value), run.theory.n + 1); n -= 1; ok = np.concatenate(allowed.get((m, n), [np.zeros(0, int)])); wrong = np.setdiff1d(records(m, n)[0], ok)
        stray += [dict(observer=run.ids[m], target=run.names[n], frame=int(f)) for f in wrong]
    return stray


def crossings(run, rows):
    """First and last frame with pixels of every seen passage, against the centre's crossing and against the frames theory demands."""
    th = run.theory; out = []
    for row in rows:
        if not len(row['seen']) or row['clear'] is None:
            continue
        for side, first in (('entry', True), ('exit', False)):
            pick = 0 if first else -1; border = row['clear'][pick] == row['centre'][pick]; expected = row['clear'][pick]; seen = int(row['seen'][pick])
            if (row['first'] == 0) if first else (row['last'] >= run.total - 1):
                continue  # already in view when the run starts or ends
            e = dict(observer=run.ids[row['observer']], target=run.names[row['target']], side=side, type='edge' if border else 'earth_or_shadow', theory_frame=expected, seen_frame=seen, frames=seen - expected)
            if border:  # the moment between two frames at which the centre crosses the border
                m, n = np.array([row['observer']]), np.array([row['target']]); a, b = ((expected - 1)/th.fps, expected/th.fps) if first else (expected/th.fps, (expected + 1)/th.fps)
                for _ in range(30):
                    mid = (a + b)/2; u, v, _, _ = th.view(np.array([mid]), m, n); a, b = (a, mid) if (th.outside(u, v, m)[0] == 0) == first else (mid, b)
                e.update(theory_s=round((a + b)/2, 6), seconds=round(seen/th.fps - (a + b)/2, 6))
            if abs(e['frames']) > 1:  # what theory says about each frame between the two
                early = seen < expected if first else seen > expected; between = np.arange(min(seen, expected), max(seen, expected)) + (0 if first else 1); may, must = np.isin(between, row['may']), np.isin(between, row['may'][row['must']])
                if early:
                    e['between'] = dict(wide=int(may.sum()), unexplained=int((np.isin(between, row['seen']) & ~may).sum())); e['cause'] = 'unexplained' if e['between']['unexplained'] else 'size' if border else 'limb'
                else:
                    why = {c: int(np.isin(between, row['lost'][row['cause'] == c]).sum()) for c in CAUSES}; e['between'] = dict(no_pixel=int((~may).sum()), borderline=int((may & ~must).sum()), **why)
                    e['cause'] = 'unexplained' if why['unexplained'] else 'no_pixel' if e['between']['no_pixel'] >= max(why.values()) else max(why, key=why.get)
            out.append(e)
    return out


def summary(run, rows, stray):
    count = {}
    for row in rows:
        count[row['result']] = count.get(row['result'], 0) + 1
    must = sum(int(r['must'].sum()) for r in rows); lost = {c: sum(int((r['cause'] == c).sum()) for r in rows) for c in CAUSES}; bad = [r for r in rows if (r['cause'] == 'unexplained').any()]
    return dict(passages=len(rows), results=count, expected=sum(bool(r['must'].any()) for r in rows), frames_must=must, frames_must_seen=must - sum(lost.values()), frames_lost=lost, frames_filtered_inferred=sum(r.get('filtered_inferred', 0) for r in rows), frames_seen=sum(len(r['seen']) for r in rows), frames_borderline=sum(int((~r['must']).sum()) for r in rows), frames_seen_but_excluded=len(stray), excluded_examples=stray[:10],
                unexplained=[dict(observer=run.ids[r['observer']], target=run.names[r['target']], first_frame=r['first'], last_frame=r['last'], frames_without_cause=int((r['cause'] == 'unexplained').sum()), first_without_cause=int(r['lost'][r['cause'] == 'unexplained'][0]), widest_px=round(r['widest_px'], 2)) for r in bad][:50], passages_with_unexplained=len(bad))
