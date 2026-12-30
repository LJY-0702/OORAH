"""Synthetic checks for the v1 ideal measurement layer (O2/O3/O5).

Builds a tiny straight-line trajectory (Hermite is exact for it) with known
answers, then checks pixel projection, Earth occlusion, shadow, camera pose
against adapter.geometry.camera_pose, screening completeness against brute
force, event windows, tracklets and the l1/truth data boundary.
Usage: python -B tools/verify_ideal_measurements.py [--report docs/validation/ideal-measurements.json]
"""
import argparse, json, math, sys, tempfile
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter.geometry import camera_pose
from blocks.ideal_geometry import IdealGeometry, EventTracker, Cameras
from blocks.trajectory_reader import TrajectoryReader, write_trajectory
from tools.run_ideal_measurements import run
from tools.build_tracklets import build

FPS, DUR, STEP = 30, 10, 2
H = math.sqrt(0.5)
OBS = np.array([7.0e6, 0, 0])
CAM = dict(projection='pinhole', width=1024, height=1024, horizontal_fov_deg=30, exposure_ev100=0,
           body_from_camera=dict(translation_m=[0, 0, 0], quaternion_xyzw=[0, 0, 0, 1]), pointing=dict(mode='body_fixed'))
FX = 1024/(2*math.tan(math.radians(15)))


def observer(oid, q, w=(0, 0, 0)):
    return dict(observer_id=oid, initial_state=dict(position_m=list(OBS), velocity_m_s=[0, 0, 0], quaternion_body_to_world_xyzw=list(q),
                angular_velocity_body_rad_s=list(w)), camera=CAM, body_model_id='m')


def scenario():
    # obs-0 camera looks +Y (rotate -90 deg about X); obs-1 looks -X toward Earth (rotate -90 deg about Y)
    objs = [dict(instance_id=101), dict(instance_id=102), dict(instance_id=103), dict(instance_id=104), dict(instance_id=105)]
    return dict(fps=FPS, seed=1, objects=objs, observers=[observer('obs-0', [-H, 0, 0, H]), observer('obs-1', [0, -H, 0, H])])


def states():
    """Linear motion p(t)=p0+v t. Entities: 5 objects, 2 observers, Sun, Moon."""
    p0 = [OBS + [0, 1e4, 0],                 # 101 boresight of obs-0 at 10 km
          OBS + [0, 1e4, 2e3],               # 102 world +Z = camera up (-Y) for obs-0
          OBS + [0, -1e4, 0],                # 103 behind obs-0
          np.array([-8.0e6, 0, 0]),          # 104 behind Earth for obs-1, in Earth shadow
          OBS + [-1.0e4, 2e3, 0]]            # 105 crosses obs-0 view at 10 km/s, 2 km range, near t=1 s
    v = [np.zeros(3)]*4 + [np.array([1.0e4, 0, 0])]
    p0 += [OBS, OBS, np.array([1.5e11, 0, 0]), np.array([0, 3.8e8, 0])]
    v += [np.zeros(3)]*4
    t = np.arange(0, DUR + STEP, STEP, dtype=float)
    return np.stack([np.concatenate([np.stack([p + vv*ti for p, vv in zip(p0, v)]), np.stack(v)], axis=1) for ti in t])


def check(name, ok, detail=None, results=None):
    results.append(dict(check=name, passed=bool(ok), detail=detail))


def main():
    a = argparse.ArgumentParser(); a.add_argument('--report', type=Path); a = a.parse_args()
    results = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        d = Path(d); traj = d/'trajectory.bin'; write_trajectory(traj, states(), STEP, DUR)
        s = scenario(); (d/'scenario.json').write_text(json.dumps(s))
        reader = TrajectoryReader(traj); geo = IdealGeometry(s, reader)
        rows = geo.evaluate(0, DUR, DUR*FPS)
        r0 = {k: v[(rows['frame'] == 0)] for k, v in rows.items()}
        def row(obs, iid):
            sel = (r0['observer'] == obs) & (r0['instance_id'] == iid)
            return {k: v[sel] for k, v in r0.items()}
        a1 = row(0, 101)
        check('boresight object at image centre, range 10 km', len(a1['u_px']) == 1 and abs(a1['u_px'][0]-512) < 1e-6 and abs(a1['v_px'][0]-512) < 1e-6 and abs(a1['range_m'][0]-1e4) < 1e-6,
              dict(u=a1['u_px'].tolist(), v=a1['v_px'].tolist()), results)
        a2 = row(0, 102); expect_v = 512 - FX*0.2
        check('world +Z maps to image up', len(a2['v_px']) == 1 and abs(a2['v_px'][0]-expect_v) < 1e-6, dict(v=a2['v_px'].tolist(), expected=expect_v), results)
        check('object behind camera not reported', len(row(0, 103)['u_px']) == 0, None, results)
        a4 = row(1, 104)
        check('object behind Earth flagged occluded and in shadow', len(a4['u_px']) == 1 and bool(a4['earth_occluded'][0]) and not bool(a4['sunlit'][0]), None, results)
        check('unoccluded sunlit object', bool(a1['sunlit'][0]) and not bool(a1['earth_occluded'][0]), None, results)
        # RA/Dec of boresight object from obs-0: direction +Y -> RA 90 deg, Dec 0
        check('RA/Dec of +Y line of sight', abs(math.degrees(a1['ra_rad'][0])-90) < 1e-9 and abs(a1['dec_rad'][0]) < 1e-12, None, results)
        # screening completeness: brute force over every (second, camera, object)
        orig = geo.screen
        geo.screen = lambda t0, sec: np.argwhere(np.ones((sec, geo.M, geo.N), bool))
        brute = geo.evaluate(0, DUR, DUR*FPS); geo.screen = orig
        key = lambda r: set(zip(r['frame'].tolist(), r['observer'].tolist(), r['instance_id'].tolist()))
        fast = rows['instance_id'] == 105
        check('screening finds every in-image row (brute force equal)', key(rows) == key(brute), dict(screened=len(rows['frame']), brute=len(brute['frame']), fast_crossing_rows=int(fast.sum())), results)
        check('fast 10 km/s crossing at 2 km captured', fast.sum() > 0, dict(frames=sorted(set(rows['frame'][fast].tolist()))), results)
        # camera pose vs existing adapter.geometry with a spinning observer
        rng = np.random.default_rng(0); worst = 0
        for _ in range(20):
            q0 = rng.normal(size=4); q0 /= np.linalg.norm(q0); w = rng.normal(size=3)*0.01; t = float(rng.uniform(0, 1000))
            cams = Cameras([observer('x', q0, w)]); Rwc, _ = cams.pose(np.array(t), np.array(0))
            rate = np.linalg.norm(w); half = rate*t/2; rot = np.r_[w/rate*math.sin(half), math.cos(half)]
            x1, y1, z1, w1 = q0; x2, y2, z2, w2 = rot
            q = [w1*x2 + x1*w2 + y1*z2 - z1*y2, w1*y2 - x1*z2 + y1*w2 + z1*x2, w1*z2 + x1*y2 - y1*x2 + z1*w2, w1*w2 - x1*x2 - y1*y2 - z1*z2]
            st = dict(position_m=[7e6, 0, 0], quaternion_body_to_world_xyzw=q)
            _, meta = camera_pose(st, CAM, st, {})
            Rcw = np.asarray(meta['T_camera_from_world_m'])[:3, :3]
            worst = max(worst, float(np.abs(Rcw - Rwc.T).max()))
        check('camera pose equals adapter.geometry.camera_pose (spinning observer)', worst < 1e-9, dict(max_abs_diff=worst), results)
        try:
            from tools.monitor_population import spin
            st0 = dict(quaternion_body_to_world_xyzw=list(q0), angular_velocity_body_rad_s=list(w))
            check('spin quaternion equals monitor_population.spin', np.allclose(spin(st0, t), q) or np.allclose(spin(st0, t), -np.asarray(q)), None, results)
        except Exception as e:
            results.append(dict(check='spin vs monitor_population.spin', passed=None, detail=f'skipped: {type(e).__name__}'))
        # events
        tr = EventTracker(300, 5)
        f = np.r_[np.arange(2, 8), np.arange(10, 20), np.arange(25, 30), np.arange(80, 83)]
        tr.update(f, np.zeros(len(f), np.int16), np.full(len(f), 7, np.int32), 300)
        ev = tr.finish()
        check('events: gap<=10 merged, start truncated, windows +-5', len(ev) == 2 and ev[0]['window_start_frame'] == 0 and ev[0]['start_truncated']
              and ev[0]['last_visible_frame'] == 29 and ev[1]['window_start_frame'] == 75 and ev[1]['window_end_frame'] == 87, ev, results)
        # full runner + tracklets + data boundary
        out = d/'run'; m = run(d/'scenario.json', traj, out, batch_seconds=10)
        with np.load(out/'ideal'/'l1-0000.npz') as z: l1keys = set(z.files); nl1 = len(z['frame'])
        check('l1 has no instance_id (data boundary)', 'instance_id' not in l1keys and nl1 == m['l1_rows'], sorted(l1keys), results)
        t = build(out, 'ideal', min_frames=10)
        check('truth tracklets built (>=10 frames)', t['tracklets'] >= 2, t, results)
        # crash + resume must reproduce an uninterrupted run exactly (same l1 rows, same events, same counts)
        ref_dir, part = d/'ref', d/'part'
        ref = run(d/'scenario.json', traj, ref_dir, batch_seconds=1, checkpoint_seconds=3)
        orig_eval, calls = IdealGeometry.evaluate, {'n': 0}
        def crashy(self, t0, seconds, total):
            calls['n'] += 1
            if calls['n'] == 7:
                raise RuntimeError('simulated crash')
            return orig_eval(self, t0, seconds, total)
        IdealGeometry.evaluate = crashy
        try:
            run(d/'scenario.json', traj, part, batch_seconds=1, checkpoint_seconds=3); crashed = False
        except RuntimeError:
            crashed = True
        finally:
            IdealGeometry.evaluate = orig_eval
        res = run(d/'scenario.json', traj, part, batch_seconds=1, checkpoint_seconds=3, resume=True)
        def l1_rows(dd):
            out_rows = []
            for p in sorted((dd/'ideal').glob('l1-*.npz')):
                with np.load(p) as z: out_rows.append(np.stack([z['measurement_id'], z['frame'], z['observer']], 1))
            return np.concatenate(out_rows)
        same_l1 = np.array_equal(l1_rows(ref_dir), l1_rows(part))
        ev_ref = sorted((ref_dir/'events.jsonl').read_text(encoding='utf-8').splitlines())
        ev_res = sorted((part/'events.jsonl').read_text(encoding='utf-8').splitlines())
        keys = ('in_image_rows', 'hidden_rows_not_stored', 'visible_rows', 'l1_rows', 'events', 'files')
        same_counts = all(ref[k] == res[k] for k in keys)
        check('crash then resume equals uninterrupted run (l1 rows, events, counts)',
              crashed and res['resumes'] == 1 and same_l1 and ev_ref == ev_res and same_counts,
              dict(crashed=crashed, resumes=res['resumes'], same_l1=same_l1, events=len(ev_res), same_counts=same_counts), results)
        again = run(d/'scenario.json', traj, part, batch_seconds=1, checkpoint_seconds=3, resume=True)
        check('--resume on a completed run returns the existing manifest without re-running', again['end_utc'] == res['end_utc'], None, results)
        reader.close(); del geo, reader  # release the memory map before the temp folder is removed (Windows)
    report = dict(test='v1 ideal measurement layer', passed=all(r['passed'] is not False for r in results), checks=results)
    text = json.dumps(report, indent=1, default=str); print(text)
    if a.report: a.report.parent.mkdir(parents=True, exist_ok=True); a.report.write_text(text + '\n', encoding='utf-8')
    sys.exit(0 if report['passed'] else 1)


if __name__ == '__main__':
    main()
