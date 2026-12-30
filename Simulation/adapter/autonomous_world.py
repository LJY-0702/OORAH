"""Prepare one autonomous Unreal world; asynchronously consume image packets."""
from collections import deque
import concurrent.futures
import copy
import hashlib
import json
import math
import multiprocessing
import os
from pathlib import Path
import shutil
import struct
import sys
import time
import numpy as np
from PIL import Image
from contracts.validate import read,validate
from adapter.geometry import object_pose,camera_pose,rotation,vector,S
from adapter.environment import Environment
from adapter.live_world import atomic_json,sun_proxy,read_capture_ack
from adapter.trajectory import Trajectory
from adapter.spool import SpoolDeleter,read_packet
from adapter.consumer_worker import process_packet
from adapter.fsutil import link_tree
from assets.solar_disc import create_solar_disc
from replay.annotations import camera_metadata
from replay.event_recorder import EventRecorder
from adapter.measurements import frame_rows,MeasurementWriter
from tools.monitor_population import spin
from tools.run_config import MAX_WORKER_PROCESSES


def worker_processes(requested):
    """Consumer worker count (None = from the CPU, 0 = in-process) and a note for the manifest, never above the Windows limit."""
    if requested == 0:
        return 0, "in-process (workers=0)"
    if requested is None:
        logical = os.cpu_count() or 4
        count = max(1, logical // 2 - 2)
        note = f"inferred physical cores {count} from logical {logical}"
    else:
        count = int(requested)
        note = f"explicit workers={count}"
    if count > MAX_WORKER_PROCESSES:
        return MAX_WORKER_PROCESSES, f"{note}, limited to {MAX_WORKER_PROCESSES}"
    return count, note


def prepare(path,root,trajectory_report,sensor=None):
    """sensor: settings of sensor mode (V2-13), or None for version 1 output, whose files do not change."""
    path=Path(path).resolve();root=Path(root).resolve();s=read(path)
    if 'fps' not in s:raise ValueError('A rendered run needs the same camera on every observer; this world has one fps per camera')
    models={};packages={}
    for reference in s['model_packages']:
        source=(path.parent/reference['manifest']).resolve();m=read(source);models[m['model_id']]=m
        folder=root/'packages'/m['model_id'];link_tree(source.parent,folder);packages[m['model_id']]=str(folder/'package.json')
    env=Environment(s,path.parent,root,persistent=True,full_sky=True)
    initial=dict(schema_version=1,frame_index=0,timestamp_s=0,epoch_utc=s['epoch_utc'],
        objects=[dict(instance_id=o['instance_id'],exists=True,state=o['initial_state']) for o in s['objects']],
        observers=[dict(observer_id=o['observer_id'],state=o['initial_state']) for o in s['observers']])
    definitions=s['objects']+s['observers'];first=s['observers'][0];origin=first['initial_state']['position_m']
    camera_format=tuple(first['camera'][k] for k in ('width','height','horizontal_fov_deg'))
    if any(tuple(o['camera'][k] for k in ('width','height','horizontal_fov_deg'))!=camera_format for o in s['observers']):
        raise ValueError('Autonomous capture requires matching configured camera formats; no silent format substitution')
    local,cam=camera_pose(first['initial_state'],first['camera'],first['initial_state'],{})
    initial_local=copy.deepcopy(local)
    background=env.frame(initial,origin,first['observer_id'],first['initial_state'],cam)
    for b in background['backgrounds']:b['position_m']=[a+b for a,b in zip(b['position_m'],vector(S,origin))]
    background['atmosphere_center_m']=[0,0,0]
    roles={}
    for i,b in enumerate(background['backgrounds']):
        package=read(b['package']);identity=package['id']
        role='stars' if identity=='hipparcos-fixed-image-cube' else ('moon' if 'moon' in identity.lower() else 'earth')
        roles[role]=f'backgrounds/{i}'
    sun_package=create_solar_disc(root/'environment/sun')
    from adapter.solar_system import SolarSystem
    solar=SolarSystem(env.astronomy.kernel,s['epoch_utc'],require_centers=('sun','earth','moon'))
    sun,direction,distance=sun_proxy(solar.snapshot(0,s['fps']),[0,0,0],sun_package,root/'environment/sun/package.json')
    roles['sun']=f"backgrounds/{len(background['backgrounds'])}";background['backgrounds'].append(sun)
    objects=[];motion=[];camera_defs=[]
    for i,entry in enumerate(definitions):
        model_id=entry['model_id'] if i<len(s['objects']) else entry.get('body_model_id')
        if not model_id:raise ValueError('Every observer needs its preserved body model')
        m=models[model_id];state=entry['initial_state']
        # D3 (T08): scale the model uniformly so its bounding-sphere diameter equals size_m; no size_m keeps the native size.
        size=entry.get('size_m') if i<len(s['objects']) else None
        k=float(size)/math.hypot(*m['dimensions_m']) if size is not None else 1.0
        if k!=1.0:m=dict(m,body_from_asset=dict(m['body_from_asset'],translation_m=[t*k for t in m['body_from_asset']['translation_m']]))
        pose=object_pose(state,m,[0,0,0])
        if i<len(s['objects']):
            field=f'objects/{i}';obj=dict(package=packages[model_id],required=True,instance_id=i+1,**pose)
            if size is not None:obj['scale_xyz']=[k,k,k]
            objects.append(obj)
        else:field=f"backgrounds/{len(background['backgrounds'])}";background['backgrounds'].append(dict(package=packages[model_id],required=True,**pose))
        qrot=rotation(state['quaternion_body_to_world_xyzw']);w=vector(S,vector(qrot,state['angular_velocity_body_rad_s']))
        motion.append(dict(field=field,rotation_deg=pose['rotation_deg'],angular_velocity_ue_world=[-a for a in w],
            offset_ue_m=vector(S,vector(qrot,m['body_from_asset']['translation_m'])),
            radius_m=math.hypot(*m['dimensions_m'])/2*k+math.hypot(*m['body_from_asset']['translation_m']),scale=k,**trajectory_report['bounds'][i]))
        if i>=len(s['objects']):
            if entry['camera']['pointing']['mode']!='body_fixed':raise ValueError('This autonomous version requires the configured body-fixed cameras; no silent mode substitution')
            local,camera=camera_pose(state,entry['camera'],state,{})
            camera_defs.append(dict(id=entry['observer_id'],entity=i,host_field=field,rotation_deg=local['rotation_deg'],
                offset_ue_m=vector(S,vector(qrot,entry['camera']['body_from_camera']['translation_m']))))
    initial_local['position_m']=vector(S,first['initial_state']['position_m'])
    scene=dict(schema_version=1,width=cam['width'],height=cam['height'],timestamp_s=0,camera=initial_local,objects=objects,
        startup_min_lit_target_pixels=0,unoccluded_mask_capture=True,**background)
    atomic_json(root/'scene.json',scene)
    settings=dict(fps=s['fps'],targets=len(s['objects']),motion=motion,cameras=camera_defs,background_roles=roles,sun_distance_0_m=distance)
    if sensor is not None:
        from adapter.sensor_scene import prepare as prepare_sensor
        assets=Path(__file__).resolve().parents[1]/'.setup-cache/environment-assets'
        settings['sensor']=prepare_sensor(s,models,root,sensor,assets/'hipparcos.fits',env.astronomy.kernel)
    atomic_json(root/'world.json',settings);env.save(root)
    return s


class PacketConsumer:
    def __init__(self, scenario, root, ffmpeg, duration=None, padding_frames=5, storage=None, workers=0, max_in_flight=32, seed=None, restore=None, checkpoint_interval_s=60):
        self.s = scenario
        self.root = Path(root).resolve()
        self.fps = scenario['fps']
        self.ffmpeg = ffmpeg
        self.traj = Trajectory(self.root / 'native/trajectory.bin')
        self.writers = {}
        self.buffers = {}
        self.frames = 0
        self.duration = self.traj.duration if duration is None else duration
        if not 0 < self.duration <= self.traj.duration:
            raise ValueError('Recording duration outside prepared trajectory')
        self.world_is_running = None
        # Native pre-capture horizon is 0.5 s (Possible/HoldUntil), so any padding up to that is already rendered.
        if not 0 <= padding_frames <= math.ceil(0.5 * self.fps):
            raise ValueError('padding_frames exceeds the native 0.5 s pre-capture horizon')
        self.pad = padding_frames
        self.entries = scenario['objects'] + scenario['observers']
        self.n = len(scenario['objects'])
        self._in_flight = {}
        self.max_in_flight = max_in_flight
        self._first_submit_time = None
        self._drain_finished_time = None
        self.restore = restore
        self.checkpoint_interval_s = checkpoint_interval_s
        self.last_committed_world_frame = -1
        self.skip_before_frame = None

        default_storage = {
            "mode": "m1_subset",
            "full_event_fraction": 0.02,
            "min_full_events": 3,
            "seed": 0,
        }
        self.storage = copy.deepcopy(default_storage)
        if storage is not None:
            self.storage.update(storage)
        if seed is not None:
            self.storage['seed'] = seed

        self.sensor_native = str(self.root / 'native') if (self.root / 'native/sensor.json').is_file() else None
        self.workers, self.workers_note = worker_processes(workers)
        self.executor = concurrent.futures.ProcessPoolExecutor(
            max_workers=self.workers,
            mp_context=multiprocessing.get_context('spawn')
        ) if self.workers else None

        self.capture_manifest = dict(
            status='running',
            fps=self.fps,
            native_session=dict(scene_initializations=1),
            events=[],
        )
        (self.root / 'capture').mkdir(exist_ok=True)
        self.scratch_dir = self.root / 'capture/scratch'
        self.scratch_dir.mkdir(exist_ok=True)

        if restore is not None:
            self.capture_index_base = restore.get('capture_index_base', 0)
            self.restart_frame = restore.get('restart_frame', 0)
            self.skip_before_frame = self.restart_frame
            self.last_index = self.capture_index_base - 1
            self.committed = self.capture_index_base
            self.frames = self.committed
            self.last_committed_world_frame = restore.get('last_committed_world_frame', self.restart_frame - 1)
            keep_events = restore.get('keep_events', [])
            self.total_started_events = len(keep_events)

            keep_by_observer = {}
            for ev in keep_events:
                oid = ev.get('observer_id')
                if oid:
                    clean_ev = dict(ev)
                    clean_ev.pop('window_start_frame', None)
                    clean_ev.pop('window_end_frame', None)
                    clean_ev.pop('observer_id', None)
                    keep_by_observer.setdefault(oid, []).append(clean_ev)

            first_cam = self.s['observers'][0]['camera']
            for obs in self.s['observers']:
                oid = obs['observer_id']
                self.writers[oid] = EventRecorder(
                    self.root / 'capture/rendered/fleet/events' / oid,
                    self.ffmpeg,
                    self.fps,
                    first_cam['width'],
                    first_cam['height'],
                    padding_frames=self.pad,
                    event_callback=lambda event, idx, observer=oid: self.event_callback(observer, event, idx),
                    full_decider=self.full_decider,
                    observer_id=oid,
                    completed=keep_by_observer.get(oid, []),
                )

            meas_dir = self.root / 'capture/measurements'
            if not (meas_dir / 'index.json').is_file() and (self.root / 'measurements' / 'index.json').is_file():
                meas_dir = self.root / 'measurements'
            chunk_files = list(meas_dir.glob('measurements-*.npz'))
            chunk_count = max([int(f.stem.split('-')[-1]) for f in chunk_files], default=0)
            meas_obs = restore.get('measurement_observers') or [o['observer_id'] for o in self.s['observers']]
            self.measurements = MeasurementWriter(meas_dir, observers=meas_obs, chunks=chunk_count)

            (self.root / 'world').mkdir(exist_ok=True)
            self.world_log = (self.root / 'world/worldstate.jsonl').open('a', encoding='utf-8')
            step = 60 * self.fps
            self.map_next = math.ceil(self.restart_frame / step) * step
            self.map_last = (self.map_next - step) / self.fps if self.map_next >= step else -math.inf
        else:
            self.last_index = -1
            self.committed = 0
            self.total_started_events = 0
            self.measurements = MeasurementWriter(self.root / 'capture/measurements')
            (self.root / 'world').mkdir(exist_ok=True)
            self.world_log = (self.root / 'world/worldstate.jsonl').open('w', encoding='utf-8')
            self.map_last = -math.inf
            self.map_next = 0
            self.advance_map(0)

        self.spool = SpoolDeleter()

    @property
    def in_flight(self) -> int:
        return len(self._in_flight)

    def full_decider(self, observer_id, seq):
        self.total_started_events += 1
        mode = self.storage.get('mode', 'm1_subset')
        if mode == 'full':
            return True
        min_full = self.storage.get('min_full_events', 3)
        if self.total_started_events <= min_full:
            return True
        seed = self.storage.get('seed', 0)
        frac = float(self.storage.get('full_event_fraction', 0.02))
        key = f"{seed}:{observer_id}:{seq}"
        h = hashlib.sha256(key.encode('utf-8')).hexdigest()
        val = int(h[:8], 16) / (2**32)
        return val < frac

    def advance_map(self, elapsed):
        """Sample the shared trajectory even when no camera is capturing."""
        last = round(self.duration * self.fps) - 1
        limit = min(last, math.floor(elapsed * self.fps + 1e-6))
        while self.map_next <= limit:
            self.world_log.write(json.dumps(self.world(self.map_next), separators=(',', ':')) + '\n')
            self.map_last = self.map_next / self.fps
            self.map_next += 60 * self.fps
        self.world_log.flush()

    def world(self, frame):
        t = frame / self.fps
        vectors = self.traj.at(t)
        states = []
        for entry, v in zip(self.entries, vectors):
            states.append(dict(
                position_m=v[:3].tolist(),
                velocity_m_s=v[3:].tolist(),
                quaternion_body_to_world_xyzw=spin(entry['initial_state'], t),
                angular_velocity_body_rad_s=entry['initial_state']['angular_velocity_body_rad_s']
            ))
        return dict(
            contract='bastion.worldstate',
            schema_version=1,
            scenario_id=self.s['scenario_id'],
            epoch_utc=self.s['epoch_utc'],
            frame_index=frame,
            timestamp_s=t,
            fps=self.fps,
            world_frame='GCRF',
            dynamics=self.s['dynamics'],
            objects=[dict(instance_id=e['instance_id'], exists=True, state=state) for e, state in zip(self.s['objects'], states[:self.n])],
            observers=[dict(observer_id=e['observer_id'], state=state) for e, state in zip(self.s['observers'], states[self.n:])],
            producer=dict(name='bastion-gmat-hermite-trajectory', version='1.0.0', evidence_kind='simulated')
        )

    def event_callback(self, oid, event, index):
        if event == 'event_encoder_started' and self.world_is_running is not None:
            active = self.writers[oid].active
            if active and active.get('encoder') is not None:
                active['encoder'].world_running_at_start = self.world_is_running()

    def submit(self, path):
        path = Path(path)
        stem = path.stem
        seq = int(stem) if stem.isdigit() else (self.last_index + 1 + len(self._in_flight))
        if self._first_submit_time is None:
            self._first_submit_time = time.monotonic()

        if self.skip_before_frame is not None:
            blob = read_packet(path)
            length = struct.unpack_from('<I', blob)[0]
            meta = json.loads(blob[4:4 + length])
            frame = meta['world_frame_index']
            index = meta['capture_index']
            if frame < self.skip_before_frame:
                if index != self.last_index + 1:
                    raise ValueError('Native packet time/order mismatch')
                self.last_index = index
                self.committed += 1
                self.frames = self.committed
                self.spool.remove(path)
                return
            else:
                self.skip_before_frame = None

        since = time.monotonic()
        while self.in_flight >= self.max_in_flight:
            if self.poll() == 0:
                next_seq = self.last_index + 1
                if next_seq in self._in_flight:
                    task = self._in_flight[next_seq][1]
                    if hasattr(task, 'result'):
                        task.result(timeout=self.STALL_TIMEOUT_S)
                    self.poll()
                else:
                    self._check_stall(since)
                    time.sleep(0.001)
            else:
                since = time.monotonic()

        if self.executor is not None:
            fut = self.executor.submit(process_packet, str(path), self.n, str(self.scratch_dir), compress_level=self.storage.get('png_compress_level', 1), sensor_native=self.sensor_native)
            self._in_flight[seq] = (path, fut)
        else:
            res = process_packet(str(path), self.n, str(self.scratch_dir), compress_level=self.storage.get('png_compress_level', 1), sensor_native=self.sensor_native)
            self._in_flight[seq] = (path, res)

    def poll(self) -> int:
        committed_count = 0
        while True:
            next_seq = self.last_index + 1
            if next_seq not in self._in_flight:
                break
            path, task = self._in_flight[next_seq]
            if hasattr(task, 'done'):
                if not task.done():
                    break
                res = task.result()
            else:
                res = task

            del self._in_flight[next_seq]
            self._commit(path, res)
            committed_count += 1
        return committed_count

    STALL_TIMEOUT_S = 120.0

    def _check_stall(self, since):
        """Fail loudly instead of spinning forever when the next capture can never be committed."""
        if time.monotonic() - since > self.STALL_TIMEOUT_S:
            pending = sorted(self._in_flight)[:10]
            raise RuntimeError(f'Consumer stalled: no capture committed for {self.STALL_TIMEOUT_S:.0f} s; '
                               f'next expected capture {self.last_index + 1}, in flight {pending} '
                               f'(a worker may have died or a packet was never submitted)')

    def drain(self):
        since = time.monotonic()
        while self.in_flight > 0:
            if self.poll() == 0:
                next_seq = self.last_index + 1
                if next_seq in self._in_flight:
                    task = self._in_flight[next_seq][1]
                    if hasattr(task, 'result'):
                        task.result(timeout=self.STALL_TIMEOUT_S)
                    self.poll()
                else:
                    self._check_stall(since)
                    time.sleep(0.001)
            else:
                since = time.monotonic()
        self._drain_finished_time = time.monotonic()

    def consume(self, path):
        self.submit(path)
        self.drain()

    def _commit(self, path, res):
        meta = res['meta']
        folder = Path(res['folder'])
        counts = res['counts']
        potential = res['potential']
        rows = res['rows']

        oid = meta['observer_id']
        frame = meta['world_frame_index']
        index = meta['capture_index']

        fault = os.environ.get('BASTION_FAULT')
        if fault:
            parts = fault.split('@', 1)
            if len(parts) == 2 and parts[1].strip().isdigit():
                f_type, f_n = parts[0].strip(), int(parts[1].strip())
                if index == f_n:
                    if f_type == 'consumer':
                        raise RuntimeError(f'BASTION_FAULT injected consumer failure at capture {index}')
                    elif f_type == 'vanish':
                        sys.stderr.flush()
                        os._exit(3)

        t = frame / self.fps
        if t != meta['timestamp_s'] or index != self.last_index + 1:
            raise ValueError('Native packet time/order mismatch')
        self.last_index = index
        self.committed += 1
        self.frames = self.committed
        self.last_committed_world_frame = frame

        counts_arr = np.asarray(counts)
        potential_arr = np.asarray(potential)
        visible = [self.s['objects'][i - 1]['instance_id'] for i in np.flatnonzero(counts_arr[1:]) + 1]
        hold = [self.s['objects'][i - 1]['instance_id'] for i in np.flatnonzero(potential_arr[1:]) + 1]

        if oid not in self.writers:
            self.writers[oid] = EventRecorder(
                self.root / 'capture/rendered/fleet/events' / oid,
                self.ffmpeg,
                self.fps,
                meta['width'],
                meta['height'],
                padding_frames=self.pad,
                event_callback=lambda event, idx, observer=oid: self.event_callback(observer, event, idx),
                full_decider=self.full_decider,
                observer_id=oid,
            )

        world = self.world(frame)
        observer = world['observers'][meta['observer_index'] - self.n]['state']
        pose = dict(
            position_m=meta['camera_position_ue_m'],
            rotation_deg=meta['camera_rotation_deg'],
            horizontal_fov_deg=self.s['observers'][0]['camera']['horizontal_fov_deg']
        )
        local_camera = camera_metadata(pose, meta['width'], meta['height'])
        T = np.asarray(local_camera['T_camera_from_world_m'])
        T[:3, 1] *= -1
        camera = dict(
            width=meta['width'],
            height=meta['height'],
            K=local_camera['K'],
            T_camera_from_world_m=T.tolist(),
            coordinate_frame='CV_X_right_Y_down_Z_forward',
            pixel_convention='top_left_edges_pixel_centers_half'
        )

        labels = []
        for r in rows:
            if r['pixels'] > 0:
                mv = int(r['target'])
                inst_id = self.s['objects'][mv - 1]['instance_id']
                labels.append({
                    'mask_value': mv,
                    'instance_id': inst_id,
                    'bbox_xyxy': list(r['bbox']),
                    'centroid_uv': [float(r['u']), float(r['v'])],
                    'pixels': int(r['pixels']),
                })
                if 'sensor_labels' in res:
                    labels[-1].update(res['sensor_labels'][mv])
        labels.sort(key=lambda x: x['mask_value'])

        def make_annotation():
            row_by_target = {r['target']: r for r in rows}
            targets = []
            for i, obj in enumerate(world['objects']):
                dp = np.asarray(obj['state']['position_m']) - observer['position_m']
                dv = np.asarray(obj['state']['velocity_m_s']) - observer['velocity_m_s']
                distance = float(np.linalg.norm(dp))
                target_id = i + 1
                r = row_by_target.get(target_id)
                bbox = list(r['bbox']) if (counts[target_id] and r and r['pixels'] > 0) else None
                targets.append(dict(
                    instance_id=obj['instance_id'],
                    exists=True,
                    world_state=obj['state'],
                    range_m=distance,
                    relative_position_world_m=dp.tolist(),
                    relative_velocity_world_m_s=dv.tolist(),
                    range_rate_m_s=float(np.dot(dp, dv) / distance),
                    visible_pixel_count=int(counts[target_id]),
                    visible_bbox_xyxy=bbox,
                    visibility_reason='visible' if counts[target_id] else 'unknown',
                    visibility_reason_basis='pixel_mask' if counts[target_id] else 'undetermined',
                    mask_value=target_id
                ))
            return dict(
                contract='bastion.observation',
                schema_version=1,
                scenario_id=self.s['scenario_id'],
                epoch_utc=self.s['epoch_utc'],
                frame_index=frame,
                timestamp_s=t,
                fps=self.fps,
                observer_id=oid,
                inputs=dict(rgb_file='rgb.png', observer_navigation_state=observer, navigation_source='truth', camera=camera),
                truth=dict(
                    world_frame='GCRF',
                    relative_reference='observer_body_origin_center_of_mass',
                    targets=targets,
                    mask_file='mask.png',
                    observer_world_state=observer,
                    camera=camera,
                    orbit_representation='state_vector_at_epoch_with_gravity_model',
                    gravity_mu_m3_s2=self.s['dynamics']['gravity_mu_m3_s2']
                ),
                producer=dict(name='bastion-autonomous-render-adapter', version='1.0.0', evidence_kind='simulated')
            )

        envelope = dict(
            frame_index=frame,
            timestamp_s=t,
            capture_index=index,
            observer_id=oid,
            unoccluded_pixel_counts={str(i): int(v) for i, v in enumerate(potential)},
            asynchronous_gpu_readback=True,
            per_frame_png_ack_used=False,
            trajectory_interpolation='cubic Hermite',
            fixed_star_background=True
        )
        vectors = self.traj.at(t)
        envelope['celestial_geocentric_states'] = {
            name: dict(position_m=v[:3].tolist(), velocity_m_s=v[3:].tolist())
            for name, v in zip(('sun', 'moon'), vectors[len(self.entries):])
        }

        extra = dict(sensor=str(folder / 'sensor.png')) if self.sensor_native else {}
        self.writers[oid].push(
            dict(
                **extra,
                world_frame_index=frame,
                timestamp_s=t,
                rgb=str(folder / 'rgb.png'),
                instance_mask=str(folder / 'mask.png'),
                unoccluded_instance_mask=str(folder / 'aux.png'),
                _annotation=make_annotation,
                _capture_link=envelope,
                _worldstate=world,
                _labels=labels
            ),
            visible,
            hold
        )

        if rows:
            truth = [
                dict(
                    target=r['target'],
                    position_m=world['objects'][r['target'] - 1]['state']['position_m'],
                    velocity_m_s=world['objects'][r['target'] - 1]['state']['velocity_m_s']
                )
                for r in rows
            ]
            self.measurements.add(
                oid,
                frame,
                t,
                rows,
                dict(
                    position_m=observer['position_m'],
                    velocity_m_s=observer['velocity_m_s'],
                    quaternion=observer['quaternion_body_to_world_xyzw']
                ),
                truth
            )

        pending = self.buffers.setdefault(oid, deque())
        pending.append(folder)
        if len(pending) > self.pad + 1:
            shutil.rmtree(pending.popleft())

        self.advance_map(t)
        self.spool.remove(path)

    def checkpoint(self):
        from datetime import datetime, timezone
        self.measurements.flush()
        closed_events = []
        for oid, recorder in self.writers.items():
            for ev in recorder.completed:
                ev_copy = dict(ev)
                ev_copy['observer_id'] = oid
                if 'frames' in ev_copy and ev_copy['frames']:
                    ev_copy['window_start_frame'] = ev_copy['frames'][0]['world_frame_index']
                    ev_copy['window_end_frame'] = ev_copy['frames'][-1]['world_frame_index']
                elif 'first_frame' in ev_copy and 'last_frame' in ev_copy:
                    ev_copy['window_start_frame'] = ev_copy['first_frame']
                    ev_copy['window_end_frame'] = ev_copy['last_frame']
                else:
                    ev_copy['window_start_frame'] = ev_copy.get('first_visible_world_frame', 0)
                    ev_copy['window_end_frame'] = ev_copy.get('last_visible_world_frame', 0)
                closed_events.append(ev_copy)

        open_events = []
        for oid, recorder in self.writers.items():
            if recorder.active is not None:
                active = recorder.active
                first_written = (
                    active['frames'][0]['world_frame_index']
                    if active['frames']
                    else active['first_visible_frame']
                )
                open_events.append(dict(
                    observer_id=oid,
                    folder=str(active['folder']),
                    window_start_frame=first_written,
                    first_visible_frame=active['first_visible_frame'],
                ))

        data = dict(
            committed_captures=self.committed,
            last_committed_world_frame=self.last_committed_world_frame,
            closed_events=closed_events,
            open_events=open_events,
            measurement_chunks=self.measurements.chunks,
            measurement_observers=list(self.measurements.observers),
            map_next=self.map_next,
            events_started=self.total_started_events,
            written_utc=datetime.now(timezone.utc).isoformat(),
        )
        atomic_json(self.root / 'capture/checkpoint.json', data)

    def close(self):
        if self.executor is not None:
            self.executor.shutdown(wait=False, cancel_futures=True)
            self.executor = None
        for recorder in self.writers.values():
            recorder.abort()
        if not self.world_log.closed:
            self.world_log.close()

    def finish(self):
        self.drain()
        events = [dict(observer_id=oid, **event) for oid, writer in self.writers.items() for event in writer.finish()]
        last = round(self.duration * self.fps) - 1
        self.advance_map(last / self.fps)
        if self.map_last < last / self.fps:
            self.world_log.write(json.dumps(self.world(last), separators=(',', ':')) + '\n')
        self.world_log.close()
        self.measurements.close()
        from tools.serve_world_map import build_map
        mapping = build_map(self.root / 'world/worldstate.jsonl', self.root / 'capture/map')

        consumer_wall_s = (self._drain_finished_time - self._first_submit_time) if self._first_submit_time else 0.0
        packets_per_s = (self.committed / consumer_wall_s) if consumer_wall_s > 0 else 0.0
        consumer_info = dict(
            workers=self.workers,
            packets=self.committed,
            consumer_wall_s=consumer_wall_s,
            packets_per_s=packets_per_s,
            workers_note=self.workers_note,
        )

        self.capture_manifest.update(
            spool_cleanup=self.spool.drain(),
            status='completed',
            events=events,
            padding_frames=self.pad,
            measurement_table='capture/measurements',
            trigger_source='oracle: renderer instance mask (ground truth)',
            world_map=mapping,
            completed_frames=self.frames,
            scope='autonomous native world; asynchronous GPU readback and packet writer; no per-frame acknowledgement',
            storage=self.storage,
            consumer=consumer_info,
        )
        if self.sensor_native:
            self.capture_manifest.update(sensor=read(self.root / 'native/sensor.json'), trigger_source='oracle: expected light of a target in the image (ground truth)')
        atomic_json(self.root / 'capture/manifest.json', self.capture_manifest)
        for pending in self.buffers.values():
            while pending:
                f = Path(pending.popleft())
                if f.exists():
                    shutil.rmtree(f)
        if self.executor is not None:
            self.executor.shutdown(wait=True)
            self.executor = None
        return self.capture_manifest
