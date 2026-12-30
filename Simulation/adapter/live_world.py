"""Incremental P1/P2 world: one physical step, one shared celestial snapshot, one persistent capture.

One selected observer, a <=10 s bounded M2X run. No complete-sequence precompute.
The one-frame atomic file mailbox is explicit backpressure, not a second world.
"""
import argparse
import copy
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from contracts.validate import ContractError, read, validate
from dynamics.sequence import iter_propagate
from dynamics.worker import VERSION
from adapter.solar_system import SolarSystem, barycentric_state
from adapter.geometry import camera_pose, object_pose, vector, S, normalized, in_frame_ids
from adapter.environment import Environment
from adapter.observer import ObserverRenderer
from assets.solar_disc import create_solar_disc, NOMINAL_SOLAR_RADIUS_M
from replay.annotations import frame_annotation
from replay.live_video import LiveVideo
from replay.event_recorder import EventRecorder
from adapter.capture_scratch import CaptureScratch
from adapter.fsutil import link_tree


def atomic_json(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, separators=(',', ':'), allow_nan=False), encoding='utf-8')
    for attempt in range(100):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if attempt==99:raise
            time.sleep(.05)


def read_capture_ack(path, timeout=5):
    """An atomically published native file may briefly have a Windows lock, or be briefly absent while the
    replacement is moved into place (seen when Unreal writes its final progress as it exits)."""
    deadline=time.monotonic()+timeout
    while True:
        try:return read(path)
        except ContractError as error:
            if not isinstance(error.__cause__,(PermissionError,FileNotFoundError)) or time.monotonic()>=deadline:raise
            time.sleep(min(.05,max(0,deadline-time.monotonic())))


def sun_proxy(snapshot, origin, package, package_path, proxy_distance=1e10):
    sun = next(b for b in snapshot['bodies'] if b['body_id'] == 'sun')
    earth = next(b for b in snapshot['bodies'] if b['body_id'] == 'earth')
    local = [a-b-c for a,b,c in zip(sun['position_m'], earth['position_m'], origin)]
    distance = math.hypot(*local)
    if distance <= NOMINAL_SOLAR_RADIUS_M:
        raise ValueError('Solar proxy is only defined for an exterior observer')
    direction = normalized(local)
    # A closer sphere with the same radius/distance preserves its angular disc.
    radius = proxy_distance*NOMINAL_SOLAR_RADIUS_M/distance
    state = dict(position_m=[o+d*proxy_distance for o,d in zip(origin,direction)], quaternion_body_to_world_xyzw=[0,0,0,1])
    pose = object_pose(state, package, origin)
    return dict(package=str(package_path), required=True, scale_xyz=[radius]*3, **pose), direction, distance


def run(scenario_path, runtime, ffmpeg, output, observer_id=None, duration=None, timeout=900, startup_min_lit_target_pixels=32, shared_records=None, save_only_if_visible=False, image_detector=False, mask_events=False, capture_stream=None):
    scenario_path, runtime, ffmpeg, output = [Path(p).resolve() for p in (scenario_path,runtime,ffmpeg,output)]
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('Timeout must be finite and positive')
    scenario = read(scenario_path)
    validate(scenario, scenario_path, scenario_path.parent, True)
    if duration is not None:
        scenario['duration_s'] = duration
    if not math.isfinite(scenario['duration_s']) or not 0 < scenario['duration_s'] <= 10:
        raise ValueError('P2 bounded persistent-sky run requires duration 0..10 seconds')
    validate(scenario, scenario_path, scenario_path.parent, True)
    if scenario.get('environment',{}).get('starfield_reference') != 'Hipparcos_J1991.25_observer_GCRS':
        raise ValueError('This P2 slice requires the existing observer-aware M2X environment')
    if not runtime.is_file() or not ffmpeg.is_file():
        raise FileNotFoundError('Persistent Shipping runtime and pinned encoder are required')
    observer_id = observer_id or scenario['observers'][0]['observer_id']
    definition = next((o for o in scenario['observers'] if o['observer_id']==observer_id), None)
    if definition is None:
        raise ValueError('Selected observer is not in the scenario')
    if definition['camera']['exposure_ev100'] != 0:
        raise ValueError('Only the declared M2X manual display exposure is supported')
    if type(startup_min_lit_target_pixels) is not int or not 0 <= startup_min_lit_target_pixels <= definition['camera']['width']*definition['camera']['height']:
        raise ValueError('Invalid startup visibility gate')
    output.mkdir(parents=True, exist_ok=False)
    frames_expected = 0 if capture_stream is not None else (len(shared_records) if shared_records is not None else round(scenario['duration_s']*scenario['fps']))
    if frames_expected<1 and capture_stream is None:raise ValueError('An event clip requires at least one shared world snapshot')
    if capture_stream is not None and not mask_events:raise ValueError('Streaming fleet requires mask-events policy')
    report = dict(schema_version=1,status='initializing',scenario_id=scenario['scenario_id'],
                  observer_id=observer_id,epoch_utc=scenario['epoch_utc'],fps=scenario['fps'],
                  width=definition['camera']['width'],height=definition['camera']['height'],expected_frames=frames_expected,completed_frames=0,
                  scope='P1 ten celestial states plus P2 Earth-neighborhood persistent M2X world; one rendered observer',
                  runtime_sha256=hashlib.sha256(runtime.read_bytes()).hexdigest(),
                  ffmpeg_sha256=hashlib.sha256(ffmpeg.read_bytes()).hexdigest(),
                  approximations=['Existing Earth point-mass/torque-free dynamics and ERA orientation',
                    'No planetary body orientation kernel; Mars-Neptune are labeled barycenter proxies',
                    'Initial apparent stellar geometry with per-frame one-pixel residual/entry checks, <=10 s',
                    'M2X direct illumination plus RGB FXAA; no accepted Lumen, calibrated sensor radiometry or eclipse attenuation',
                    'Solar unlit geometric disc proxy at 1e10 m, stars at 5e10 m, beyond the Earth-neighborhood Moon; not physical Solar radiance'])
    sky_profile=scenario['environment'].get('star_display',{}).get('normalization','schematic')
    settings=scenario['environment'].get('illumination',{})
    report['render_profile']=dict(star_brightness=sky_profile,film_toe=settings.get('film_toe',.55),
        earthshine=settings.get('earthshine_enabled',False),sensor_calibrated=False)
    report['catalogue_display_only']=sky_profile=='schematic'
    report['render_profile']['target_shadow_mode']=settings.get('target_shadow_mode','none')
    report['training_eligible']=sky_profile!='schematic'
    report['world_observer_count']=len(scenario['observers'])
    report['world_target_count']=len(scenario['objects'])
    if shared_records is not None:
        report['capture_mode']='event_clip_from_shared_world'
        report['scope']='Shared orbital truth event replay; one persistent Unreal camera; no independent observer propagation'
        report['world_frame_range']=[shared_records[0]['frame_index'],shared_records[-1]['frame_index']]
    if capture_stream is not None:
        report.update(capture_mode='streaming_shared_world_fleet',scope='Incremental shared GMAT world; all observer monitors; one persistent Unreal scene',
            expected_world_frames=round(capture_stream.duration*scenario['fps']),
            pre_roll_method='Dense 0.5 s physical-state ring; same persistent scene renders buffered snapshots after mask trigger; original trigger image retained',
            physical_world_clock_monotonic=True,native_snapshot_capture_order_may_be_retrospective=True)
        report['approximations'][2]='Fixed reference-capture catalogue baked once into six PNG cube faces; shared inertial orientation, no subsequent stellar motion/parallax/aberration'
    if settings.get('earthshine_enabled',False):
        report['approximations'][3]='Sun/Moon direct plus camera-local grey Lambert finite-disk Earthshine; no target self-shadow, accepted Lumen or calibrated sensor radiometry'
    if settings.get('target_shadow_mode','none')!='none':
        report['approximations'][3]='Target-only direct Sun shadows ('+settings['target_shadow_mode']+'); Moon and grey Lambert Earthshine unshadowed; no accepted Lumen or calibrated sensor radiometry'
    if sky_profile=='schematic':
        report['approximations'].append('True catalogue positions with boosted display brightness; visualization only, not sensor/training imagery')
    encoder = process = system = recorder = None
    recorders={}
    scratch=None
    deferred_frames={}
    if mask_events:
        save_only_if_visible = True
        startup_min_lit_target_pixels = 0
    logs = []
    image_tracks=None
    image_tracks_by_camera={}
    if image_detector:
        from adapter.image_tracker import ImageTracks
        image_tracks=ImageTracks()
    started = time.monotonic()
    try:
        models, packages = {}, {}
        local_scenario = copy.deepcopy(scenario)
        for reference, local_reference in zip(scenario['model_packages'],local_scenario['model_packages']):
            source = (scenario_path.parent/reference['manifest']).resolve()
            model = read(source); models[model['model_id']] = model
            folder = output/'packages'/model['model_id']
            link_tree(source.parent,folder)
            packages[model['model_id']] = str(folder/'package.json')
            local_reference['manifest'] = f"packages/{model['model_id']}/model.json"
        environment = Environment(local_scenario,scenario_path.parent,output,persistent=True,full_sky=capture_stream is not None)
        if environment.astronomy is None:
            raise ValueError('Local astronomy inputs unavailable')
        system = SolarSystem(environment.astronomy.kernel,scenario['epoch_utc'],require_centers=('sun','earth','moon'))
        solar_folder = output/'environment'/'sun'
        solar_package = create_solar_disc(solar_folder)
        shutil.copyfile(ROOT/'docs/SOURCE_CREDITS.md',output/'SOURCE_CREDITS.md')
        with (output/'SOURCE_CREDITS.md').open('a',encoding='utf-8') as credits:
            credits.write('\nPersistent Solar disc: original BASTION sphere; IAU 2015 B3 nominal radius, see environment/sun/LICENSE.txt.\n')
        rendered = output/'rendered'/('fleet' if capture_stream is not None else observer_id)
        (rendered/'queue').mkdir(parents=True)
        (rendered/'ack').mkdir()
        if capture_stream is not None:scratch=CaptureScratch(rendered/'frames',output/'environment/apparent',math.ceil(.5*scenario['fps'])+1)
        atomic_json(rendered/'live.json',dict(schema_version=1,fps=scenario['fps'],expected_frames=frames_expected))
        if capture_stream is not None:capture_stream.heartbeat_path=rendered/'producer-heartbeat.json'
        camera = definition['camera']
        if mask_events and capture_stream is None:
            recorder = EventRecorder(rendered/'events',ffmpeg,scenario['fps'],camera['width'],camera['height'],event_callback=lambda kind,world_frame:event(kind,index,world_frame))
            recorders[observer_id]=recorder
        if capture_stream is not None:
            if any((o['camera']['width'],o['camera']['height'])!=(camera['width'],camera['height']) for o in scenario['observers']):
                raise ValueError('Fleet capture requires common image dimensions')
        if not save_only_if_visible:encoder = LiveVideo(rendered,ffmpeg,scenario['fps'],camera['width'],camera['height'],frames_expected)
        view = ObserverRenderer(scenario,[],models,packages,environment,output)
        log_paths = ['worldstate.jsonl','celestial-snapshots.jsonl','global-navigation.jsonl','annotations.jsonl','capture-links.jsonl']
        logs = [(output/name).open('w',encoding='utf-8') for name in log_paths]
        native_stdout = (rendered/'runtime-stdout.log').open('wb')
        native_stderr = (rendered/'runtime-stderr.log').open('wb')
        logs += [native_stdout,native_stderr]
        report.update(status='running',encoder_started_before_frame=None if save_only_if_visible else 0,producer_max_pending_frames=1)
        atomic_json(output/'manifest.json',report)
        frames = []
        event_log = (output/'pipeline-events.jsonl').open('w',encoding='utf-8');logs.append(event_log)
        def event(kind,index,world_index=None):
            event_log.write(json.dumps(dict(event=kind,frame_index=index,world_frame_index=world_index,wall_elapsed_s=time.monotonic()-started))+'\n');event_log.flush()
        if encoder:event('encoder_started',-1)
        records=capture_stream if capture_stream is not None else (shared_records if shared_records is not None else iter_propagate(scenario,scenario_path,VERSION))
        capture_count=0
        for index,record in enumerate(records):
            is_retro=record.get('_retro_capture',False)
            flush_original=record.get('_flush_original',False)
            if capture_stream is not None:
                observer_id=record['_capture_observer_id']
                record={k:v for k,v in record.items() if not k.startswith('_')}
                definition=next(o for o in scenario['observers'] if o['observer_id']==observer_id)
                camera=definition['camera']
                if observer_id not in recorders:
                    recorders[observer_id]=EventRecorder(rendered/'events'/observer_id,ffmpeg,scenario['fps'],camera['width'],camera['height'],event_callback=lambda kind,world_frame:event(kind,index,world_frame))
                recorder=recorders[observer_id]
            capture_count=index+1
            world_index=record['frame_index']
            event('state_produced',index)
            snapshot = system.snapshot(world_index,scenario['fps'])
            states = {o['instance_id']:o['state'] for o in record['objects']}
            observer = next(o['state'] for o in record['observers'] if o['observer_id']==observer_id)
            local_camera, camera_metadata = camera_pose(observer,definition['camera'],definition['initial_state'],states)
            background = environment.frame(record,observer['position_m'],observer_id,observer,camera_metadata)
            solar_pose, direction, distance = sun_proxy(snapshot,observer['position_m'],solar_package,solar_folder/'package.json')
            background['backgrounds'].append(solar_pose)
            # Observer bodies are known fleet members, excluded only for the
            # camera's own host; use the same global snapshot as the targets.
            definitions={o['observer_id']:o for o in scenario['observers']}
            for satellite in record['observers']:
                model_id=definitions[satellite['observer_id']].get('body_model_id')
                if satellite['observer_id']!=observer_id and model_id:
                    background['backgrounds'].append(dict(package=packages[model_id],required=True,
                        **object_pose(satellite['state'],models[model_id],observer['position_m'])))
            # Direction comes from this same shared celestial snapshot.
            rays = vector(S,[-v for v in direction])
            background['light_rotation_deg'] = [math.degrees(math.atan2(rays[2],math.hypot(rays[0],rays[1]))),math.degrees(math.atan2(rays[1],rays[0])),0]
            objects = [dict(instance_id=view.labels[o['instance_id']],package=packages[o['model_id']],required=o['required'],
                        **object_pose(states[o['instance_id']],models[o['model_id']],observer['position_m'])) for o in scenario['objects']]
            capture_id=f'frame-{index:06d}'
            scene = dict(schema_version=1,frame_index=index,snapshot_id=capture_id,width=camera['width'],height=camera['height'],
                         timestamp_s=index/scenario['fps'],world_frame_index=world_index,world_timestamp_s=record['timestamp_s'],world_snapshot_id=snapshot['snapshot_id'],camera=local_camera,objects=objects,**background)
            # This demo explicitly declares a visible daytime target at startup.
            # Other runs may leave this gate at zero for legitimate initial blank views.
            scene['startup_min_lit_target_pixels'] = startup_min_lit_target_pixels
            scene['background_reference_capture'] = image_detector
            scene['unoccluded_mask_capture'] = mask_events
            atomic_json(rendered/'queue'/f'{index:06d}.json',scene)
            if process is None:
                process = subprocess.Popen([str(runtime),'/Game/Runtime/BastionRuntime',f'-BastionLive={rendered}',
                    '-unattended','-RenderOffscreen','-nosound','-nosplash','-windowed'],cwd=runtime.parent,
                    stdout=native_stdout,stderr=native_stderr,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            acknowledgement = rendered/'ack'/f'{index:06d}.json'
            while not acknowledgement.is_file():
                if process.poll() is not None:
                    raise RuntimeError(f'Persistent renderer exited {process.returncode}; inspect {rendered}/native-session.json')
                if time.monotonic()-started > timeout:
                    raise TimeoutError(f'Persistent run exceeded {timeout} seconds at frame {index}')
                time.sleep(.01)
            native = read_capture_ack(acknowledgement)
            if mask_events and 'unoccluded_pixel_counts' not in native:
                raise ValueError('Mask events require target-only mask runtime; no geometry/brightness fallback')
            event('frame_captured',index)
            if native['status']!='success' or native['snapshot_id']!=capture_id or native['timestamp_s']!=index/scenario['fps']:
                raise ValueError('Native acknowledgement is not the requested frozen snapshot')
            frame = dict(frame_index=index,timestamp_s=index/scenario['fps'],manifest=f'frames/{index:06d}/manifest.json',
                         rgb=f'frames/{index:06d}/rgb_000000.png',instance_mask=f'frames/{index:06d}/instance_000000.png')
            if capture_stream is not None:
                frame['rgb']=str(rendered/frame['rgb'])
                frame['instance_mask']=str(rendered/frame['instance_mask'])
            visible = frame_annotation(rendered/'frames'/f'{index:06d}',scene,scene,native)
            mask_has_targets=any(o['visible_pixel_count']>0 for o in visible['objects'])
            annotation = view.annotation(record,frame,visible,camera_metadata,observer_id,producer_version='0.6.0') if (
                capture_stream is None or is_retro or mask_has_targets or (recorder and recorder.active is not None)) else None
            envelope = dict(schema_version=1,snapshot_id=snapshot['snapshot_id'],frame_index=world_index,timestamp_s=record['timestamp_s'],clip_frame_index=index,clip_timestamp_s=index/scenario['fps'],
                            observer_id=observer_id,render_origin_gcrf_m=observer['position_m'],frame=frame,
                            sun_observer_distance_m=distance,solar_angular_radius_rad=math.asin(NOMINAL_SOLAR_RADIUS_M/distance))
            global_nav = dict(schema_version=1,snapshot_id=snapshot['snapshot_id'],
                observers=[dict(observer_id=o['observer_id'],**barycentric_state(snapshot,o['state'])) for o in record['observers']],
                objects=[dict(instance_id=o['instance_id'],**barycentric_state(snapshot,o['state'])) for o in record['objects']]) if capture_stream is None else None
            if capture_stream is not None:
                envelope['celestial_snapshot']=snapshot
                envelope['astronomy']=dict(environment.frames[-1]['astronomy'])
            if mask_events:envelope['unoccluded_pixel_counts']=native['unoccluded_pixel_counts']
            if capture_stream is None:
                for handle, data in zip(logs,[record,snapshot,global_nav,annotation,envelope]):
                    handle.write(json.dumps(data,allow_nan=False)+'\n');handle.flush()
            detectable=mask_has_targets
            if save_only_if_visible:
                import numpy as np
                from PIL import Image
                detections=[]
                if image_detector or mask_has_targets or not mask_events:
                    rgb_pixels=np.asarray(Image.open(rendered/frame['rgb']).convert('RGB'))
                    mask_channels=np.asarray(Image.open(rendered/frame['instance_mask']).convert('RGB')).astype(np.uint16)
                    mask_pixels=mask_channels[:,:,0]+256*mask_channels[:,:,1]
                    bright=rgb_pixels.max(axis=2)>8
                    detections=[dict(instance_id=t['instance_id'],mask_value=t['mask_value'],visible_pixel_count=t['visible_pixel_count'],
                        bright_target_pixels=int(np.count_nonzero(bright & (mask_pixels==t['mask_value'])))) for t in (annotation['truth']['targets'] if annotation else [])
                        if capture_stream is None or t['visible_pixel_count']]
                detectable=any(d['bright_target_pixels']>0 for d in detections)
                if mask_events:
                    detectable=mask_has_targets
                image_result=None
                if image_detector:
                    from adapter.image_detector import BackgroundResidualDetector
                    reference=rendered/f'frames/{index:06d}/background_000000.png'
                    if not reference.is_file():raise RuntimeError('Image detector requires new background-reference native runtime; no mask fallback')
                    image_result=BackgroundResidualDetector().detect(rgb_pixels,np.asarray(Image.open(reference).convert('RGB')))
                    if capture_stream is not None:
                        if observer_id not in image_tracks_by_camera:image_tracks_by_camera[observer_id]=ImageTracks()
                        image_result['tracks']=[] if is_retro else image_tracks_by_camera[observer_id].update(image_result['candidates'],world_index)
                        image_result['retrospective_evaluation_only']=is_retro
                    else:image_result['tracks']=image_tracks.update(image_result['candidates'],world_index)
                    if not mask_events:detectable=image_result['detected']
                with (output/'detections.jsonl').open('a',encoding='utf-8') as detection_log:
                    detection_log.write(json.dumps(dict(world_frame_index=world_index,timestamp_s=record['timestamp_s'],clip_frame_index=index,
                        observer_id=observer_id,threshold_max_rgb=None if mask_events else 8,detected=detectable,targets=[d for d in detections if d['visible_pixel_count']] if capture_stream is not None else detections,image_detection=image_result,targets_are_evaluation_only=image_detector and not mask_events,trigger='renderer_instance_mask' if mask_events else 'legacy'))+'\n')
            if recorder and annotation is not None:
                visible_ids=[t['instance_id'] for t in annotation['truth']['targets'] if t['visible_pixel_count']>0]
                needs_history=(recorder.previous!=world_index-1 or len(recorder.buffer)<recorder.pad)
                deferred=(capture_stream is not None and not is_retro and visible_ids and recorder.active is None and needs_history
                    and capture_stream.request_preroll(observer_id,world_index))
                event_frame=dict(world_frame_index=world_index,timestamp_s=record['timestamp_s'],rgb=str(rendered/frame['rgb']),
                    instance_mask=str(rendered/frame['instance_mask']),source_annotation_index=index,annotations_file=str(output/'annotations.jsonl'),
                    capture_links_file=str(output/'capture-links.jsonl'),_annotation=annotation,_capture_link=envelope,_worldstate=record,
                    _directions_file=str(output/environment.frames[-1]['astronomy']['directions_file']))
                geometric_ids=[o['instance_id'] for o in scenario['objects'] if native['unoccluded_pixel_counts'].get(str(view.labels[o['instance_id']]),0)>0]
                event_frame['unoccluded_instance_mask']=str(rendered/'frames'/f'{index:06d}'/native['unoccluded_instance_mask'])
                if deferred:
                    deferred_frames[observer_id]=(event_frame,visible_ids,geometric_ids)
                    recorder.buffer.clear();recorder.previous=None
                else:
                    recorder.push(event_frame,visible_ids,geometric_ids)
                if flush_original:
                    original_frame,original_visible,original_geometry=deferred_frames.pop(observer_id)
                    recorder.push(original_frame,original_visible,original_geometry)
                if capture_stream is not None:
                    capture_stream.captured(observer_id,recorder.active is not None)
            if encoder is None and save_only_if_visible and detectable and not mask_events:
                encoder=LiveVideo(rendered,ffmpeg,scenario['fps'],camera['width'],camera['height'],frames_expected-index if image_detector else frames_expected)
                report['encoder_started_before_frame']=index;event('encoder_started',index)
                for prior in ([] if image_detector else frames):
                    encoder.write(rendered/prior['rgb']);event('video_frame_written',prior['frame_index'])
            if encoder:
                encoder.write(rendered/frame['rgb']);event('video_frame_written',index)
            if capture_stream is None:frames.append(frame)
            else:
                scratch.retain(observer_id,rendered/'frames'/f'{index:06d}',output/environment.frames[-1]['astronomy']['directions_file'])
                (rendered/'queue'/f'{index:06d}.json').unlink()
                acknowledgement.unlink()
            report.update(completed_frames=index+1,last_snapshot_id=snapshot['snapshot_id'])
            atomic_json(output/'manifest.json',report)
            if index in (0,29,149,299):
                print(json.dumps(dict(stage='persistent_capture',frame_index=index,snapshot_id=snapshot['snapshot_id'])),flush=True)
        if capture_stream is not None:
            atomic_json(rendered/'done.json',dict(completed_frames=capture_count))
        if process is None:raise ValueError('No native captures requested; no persistent-world verification')
        code = process.wait(timeout=60)
        native_session = read(rendered/'native-session.json')
        if code or native_session['status']!='success' or native_session['completed_frames']!=capture_count:
            raise ValueError('Native session did not complete all frames')
        video = encoder.finish() if encoder else None;encoder = None
        episodes = [dict(observer_id=oid,**episode) for oid,writer in recorders.items() for episode in writer.finish()]
        if capture_stream is not None:
            scratch.close()
            report['synchronized_event_data']='Per-event rgb/, instance/, annotations.jsonl and capture-links.jsonl; unused capture scratch discarded after pre-roll'
        if episodes:
            video=dict(episodes[0]['video'])
            video['file']=str((Path(episodes[0]['directory'])/video['file']).relative_to(rendered)).replace('\\','/')
        report['events']=episodes
        report['recording_trigger']='renderer_instance_mask' if mask_events else ('image_detector' if image_detector else 'legacy')
        if video and image_detector and not mask_events:
            start=report['encoder_started_before_frame']
            video['source_capture_start_frame']=start
            video['world_frame_indices']=[shared_records[i]['frame_index'] if shared_records is not None else i for i in range(start,frames_expected)]
            video['source_annotations_file']='../../annotations.jsonl'
            video['recording_trigger']='RGB-background residual; target masks/states evaluation only'
        if video and shared_records is not None:
            video['encoded_during_world_run']=False
            video['encoded_during_event_replay']=True
        environment.save(output)
        from tools.serve_world_map import build_map
        report['world_map']=build_map(capture_stream.output/'worldstate.jsonl' if capture_stream is not None else output/'worldstate.jsonl',output/'map')
        atomic_json(rendered/'manifest.json',dict(schema_version=1,status='success',frames=frames,video=video))
        report.update(status='completed',video=str((rendered/video['file']).relative_to(output)) if video else None,native_session=native_session,
            elapsed_wall_s=round(time.monotonic()-started,3),
            max_persistent_star_error_px=environment.max_persistent_error_px,environment_frame_count=environment.frame_count)
        atomic_json(output/'manifest.json',report)
        return report
    except Exception as error:
        report.update(status='failed',error=dict(type=type(error).__name__,message=str(error)),elapsed_wall_s=round(time.monotonic()-started,3))
        atomic_json(output/'manifest.json',report)
        raise
    finally:
        if process and process.poll() is None:
            process.kill();process.wait()
        if encoder:
            encoder.abort()
        if recorder:
            recorder.abort()
        for writer in recorders.values():writer.abort()
        if system:
            system.close()
        for handle in logs:
            handle.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario',type=Path,required=True)
    parser.add_argument('--runtime',type=Path,required=True)
    parser.add_argument('--ffmpeg',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--observer')
    parser.add_argument('--duration',type=float)
    parser.add_argument('--timeout',type=float,default=900)
    parser.add_argument('--image-detector',action='store_true')
    parser.add_argument('--mask-events',action='store_true',help='Mask trigger, 0.5 s pre/post-roll; RGB detector may run as a sidecar')
    parser.add_argument('--allow-empty-start',action='store_true',help='Permit a physically empty/dark target view at startup instead of the daytime demo visibility gate')
    args=parser.parse_args()
    try:
        result=run(args.scenario,args.runtime,args.ffmpeg,args.output,args.observer,args.duration,args.timeout,0 if args.allow_empty_start else 32,save_only_if_visible=args.image_detector or args.mask_events,image_detector=args.image_detector,mask_events=args.mask_events)
        print(json.dumps({k:result[k] for k in ('status','video','completed_frames','native_session','elapsed_wall_s','recording_trigger','world_map') if k in result}))
    except Exception as error:
        print(json.dumps(dict(status='failed',type=type(error).__name__,message=str(error))),file=sys.stderr)
        sys.exit(2)
