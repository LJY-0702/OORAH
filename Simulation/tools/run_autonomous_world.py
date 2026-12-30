"""GMAT precompute -> autonomous Unreal -> async events -> verified map and timing."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import traceback
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from adapter.trajectory import build
from adapter.autonomous_world import prepare, PacketConsumer
from adapter.live_world import atomic_json, read_capture_ack
from contracts.validate import read
from adapter.provenance import sha256_file, git_state, require_clean, progress as show_progress
from adapter.scenario_summary import physical_summary
from tools.resume_world import acquire_lock, release_lock, record_inputs, plan_resume, apply_resume
from adapter.fsutil import link_or_copy
from adapter.sensor_scene import check_prepared


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--scenario', type=Path, default=None)
    p.add_argument('--output', type=Path, default=None)
    p.add_argument('--resume', type=Path, default=None, help='Resume directory')
    p.add_argument('--config', type=Path, default=None)
    p.add_argument('--runtime', type=Path, default=ROOT / 'dist/runtime-autonomous-async-v8/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe')
    p.add_argument('--ffmpeg', type=Path, default=ROOT / '.setup-cache/ffmpeg/ffmpeg-N-127032-g6ae491a26c-win64-lgpl/bin/ffmpeg.exe')
    p.add_argument('--bug-report-dir', type=Path, default=ROOT.parent / 'lab-reports')
    p.add_argument('--days', type=float, default=5)
    p.add_argument('--duration', type=float)
    p.add_argument('--prepared', action='store_true')
    p.add_argument('--launched', action='store_true')
    p.add_argument('--writer-delay', type=float, default=0)
    p.add_argument('--padding-frames', type=int, default=None)
    p.add_argument('--min-orbit-frames', type=int, default=None)
    p.add_argument('--min-visible-pixels', type=int, default=None)
    p.add_argument('--allow-dirty', action='store_true')
    p.add_argument('--capture-capacity', type=int, default=128)
    p.add_argument('--spool-capacity', type=int, default=512)
    p.add_argument('--keep-packets', type=int, default=None)
    p.add_argument('--fixture-dir', type=Path, default=None)
    p.add_argument('--discard-packets', action='store_true', help='benchmark only: drain the spool without consuming (measures Unreal capture throughput)')
    a = p.parse_args()

    if a.resume is None:
        if a.scenario is None or a.output is None:
            p.error('--scenario and --output are required when --resume is not given')
        root = a.output.resolve()
        is_resume = False
    else:
        root = a.resume.resolve()
        is_resume = True

    if (a.keep_packets is None) != (a.fixture_dir is None):
        raise ValueError('--keep-packets and --fixture-dir must be used together')

    started = time.monotonic()
    start_utc = datetime.now(timezone.utc).isoformat()
    process = None
    consumer = None
    lock_acquired = False

    # Acquire lock: check lock before checking directory existence
    if is_resume:
        acquire_lock(root)
        lock_acquired = True
    else:
        if (root / 'run.lock').is_file():
            acquire_lock(root)
            lock_acquired = True
        if not a.prepared and not a.launched:
            root.mkdir(parents=True, exist_ok=False)
        if not lock_acquired:
            acquire_lock(root)
            lock_acquired = True

    # From here on every failure, including startup checks, leaves BUG.md. If the folder already holds an earlier attempt,
    # nothing in it is replaced until this start is accepted; a refusal is reported in its own folder instead.
    accepted = not any((root / name).exists() for name in ('manifest.json', 'timing.json', 'resume-inputs.json', 'command.json', 'runner-error.txt'))
    command = dict(argv=[sys.executable, *sys.argv], cwd=os.getcwd(), BASTION_FAULT=os.environ.get('BASTION_FAULT'), start_utc=start_utc)
    duration = a.duration if a.duration is not None else a.days * 86400
    timing = dict(status='running', start_utc=start_utc, end_utc=None, total_wall_s=0, requested_duration_s=duration)
    try:
        if accepted:
            atomic_json(root / 'command.json', command)
        elif not is_resume:
            raise RuntimeError(f'Output folder already holds a run; choose a new one or use --resume: {root}')

        from tools.run_config import load_run_config

        if is_resume:
            inputs_meta = json.loads((root / 'resume-inputs.json').read_text(encoding='utf-8'))
            scenario = read(root / 'scenario.json')
            cfg, cfg_sha = load_run_config(root / 'run-config.json')
            duration = float(inputs_meta['duration'])
            version = require_clean(git_state(ROOT.parent), a.allow_dirty)
            plan = plan_resume(root)
            apply_resume(root, plan)
            native = root / 'native'
        else:
            overrides = {}
            if a.padding_frames is not None: overrides['trigger.pad_frames'] = a.padding_frames
            if a.min_orbit_frames is not None: overrides['trigger.min_lit_frames'] = a.min_orbit_frames
            if a.min_visible_pixels is not None: overrides['trigger.min_visible_pixels'] = a.min_visible_pixels
            cfg, cfg_sha = load_run_config(a.config, overrides=overrides if overrides else None)
            version = require_clean(git_state(ROOT.parent), a.allow_dirty)
            if not a.prepared:
                if a.launched:
                    if not root.is_dir() or any(x.name not in {'launch.json', 'stdout.log', 'stderr.log', 'run.lock', 'command.json'} for x in root.iterdir()):
                        raise RuntimeError('Launched output must contain only fresh launch metadata/logs')
                (root / 'world').mkdir(parents=True, exist_ok=True)
            native = root / 'native'
            plan = None

        timing_file = root / 'timing.json'
        if is_resume and timing_file.is_file():
            try:
                timing = json.loads(timing_file.read_text(encoding='utf-8'))
                timing.update(status='running', end_utc=None)
            except Exception:
                timing = dict(status='running', start_utc=start_utc, end_utc=None, total_wall_s=0, requested_duration_s=duration,
                              scope='GMAT precompute, input preparation, autonomous world, asynchronous recording, map export and validation', prepared_inputs_excluded=a.prepared)
        else:
            timing = dict(status='running', start_utc=start_utc, end_utc=None, total_wall_s=0, requested_duration_s=duration,
                          scope='GMAT precompute, input preparation, autonomous world, asynchronous recording, map export and validation', prepared_inputs_excluded=a.prepared)
        accepted = True
        atomic_json(root / 'command.json', command)
        atomic_json(root / 'timing.json', timing)

        report = None
        if not is_resume:
            if not a.prepared:
                report = build(a.scenario, native, duration)
                scenario = prepare(a.scenario, native, report, cfg['sensor'] if cfg.get('sensor', {}).get('enabled') else None)
            else:
                report = read(native / 'manifest.json')
                scenario = read(a.scenario)
                check_prepared(native, cfg.get('sensor'), scenario['observers'][0]['camera'])
                if report['scene_id'] != scenario['scenario_id']:
                    raise ValueError('Prepared trajectory belongs to a different scenario')
            if not 1 <= a.capture_capacity <= 128 or not 1 <= a.spool_capacity <= 4096:
                raise ValueError('Invalid bounded recording capacity')
            settings = read(native / 'world.json')
            settings.update(capture_capacity=a.capture_capacity, spool_capacity=a.spool_capacity, run_duration_s=duration)
            atomic_json(native / 'world.json', settings)
            stored_scenario = json.loads(json.dumps(scenario))
            source_base = a.scenario.resolve().parent
            for model in stored_scenario['model_packages']:
                model['manifest'] = os.path.relpath((source_base / model['manifest']).resolve(), root).replace('\\', '/')
            for key in ('starfield_manifest', 'earth_manifest', 'moon_manifest'):
                if key in stored_scenario['environment']:
                    stored_scenario['environment'][key] = os.path.relpath((source_base / stored_scenario['environment'][key]).resolve(), root).replace('\\', '/')
            atomic_json(root / 'scenario.json', stored_scenario)
            if a.config:
                shutil.copyfile(a.config, root / 'run-config.json')
            else:
                (root / 'run-config.json').write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            record_inputs(root, duration, a.runtime.resolve(), a.capture_capacity, a.spool_capacity, version)
            if a.fixture_dir is not None:
                f_dir = a.fixture_dir.resolve()
                if f_dir.exists():
                    raise ValueError(f'Fixture directory already exists: {f_dir}')
                f_dir.mkdir(parents=True, exist_ok=False)
                (f_dir / 'native').mkdir(parents=True, exist_ok=True)
                (f_dir / 'packets').mkdir(parents=True, exist_ok=True)
                shutil.copyfile(root / 'scenario.json', f_dir / 'scenario.json')
                link_or_copy(native / 'trajectory.bin', f_dir / 'native' / 'trajectory.bin')
            consumer = PacketConsumer(
                scenario, root, a.ffmpeg.resolve(), duration=duration, padding_frames=cfg['trigger']['pad_frames'],
                storage=cfg['storage'], workers=cfg['consumer']['workers'], max_in_flight=cfg['consumer']['max_in_flight'],
                checkpoint_interval_s=float(cfg['consumer'].get('checkpoint_interval_s', 60))
            )
            atomic_json(native / 'consumer-progress.json', dict(consumed_captures=0))
        else:
            consumer = PacketConsumer(
                scenario, root, a.ffmpeg.resolve(), duration=duration, padding_frames=cfg['trigger']['pad_frames'],
                storage=cfg['storage'], workers=cfg['consumer']['workers'], max_in_flight=cfg['consumer']['max_in_flight'],
                restore=plan, checkpoint_interval_s=float(cfg['consumer'].get('checkpoint_interval_s', 60))
            )

        atomic_json(root / 'world/progress.json', dict(status='initializing', elapsed_s=0, total_s=duration, phase='loading autonomous Unreal', wall_s=time.monotonic() - started))
        out = (root / 'native.stdout.log').open('ab' if is_resume else 'wb')
        err = (root / 'native.stderr.log').open('ab' if is_resume else 'wb')
        runtime = a.runtime.resolve()
        process = subprocess.Popen([str(runtime), '/Game/Runtime/BastionRuntime', f'-BastionWorld={native}', '-unattended', '-RenderOffscreen', '-nosound', '-nosplash', '-windowed'], cwd=runtime.parent,
                                   stdout=out, stderr=err, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        atomic_json(root / 'native-process.json', dict(pid=process.pid, start_utc=datetime.now(timezone.utc).isoformat(), mode='autonomous trajectory playback', waits_for_per_frame_ack=False))
        consumer.world_is_running = lambda: process.poll() is None and read_capture_ack(native / 'progress.json').get('status') in ('running', 'initializing', 'recording_backpressure')

        if a.discard_packets:
            # T02 benchmark: Unreal runs as usual; packets are removed as soon as they appear (watermark kept current),
            # so the measured capture rate is the renderer's, not the consumer's. No filters, augment or validation.
            from adapter.spool import SpoolDeleter
            consumer.close();deleter=SpoolDeleter();drained=0;last_mark=0.0
            while True:
                packet=native/'spool'/f'{drained:09d}.pkt'
                if packet.exists():
                    deleter.remove(packet);drained+=1
                elif process.poll() is not None:
                    native_report=read_capture_ack(native/'native-world.json')
                    if native_report['status']!='completed' or process.returncode!=0:raise RuntimeError(native_report.get('error','Native world failed'))
                    if drained>=native_report['captures']:break
                    time.sleep(.01)
                else:time.sleep(.002)
                if time.monotonic()-last_mark>.2:
                    atomic_json(native/'consumer-progress.json',dict(consumed_captures=drained));last_mark=time.monotonic()
                    if (native/'progress.json').exists():
                        pr=read_capture_ack(native/'progress.json')
                        show_progress('模擬與擷取',pr['elapsed_s'],duration,f'已收 {drained} 張')
            deleter.drain();out.close();err.close();show_progress('模擬與擷取',duration,duration)
            wall=time.monotonic()-started
            atomic_json(root/'manifest.json',dict(status='completed',discard_packets=True,requested_duration_s=duration,native_session=native_report,
                captures=native_report['captures'],total_wall_s=wall,program_version=version))
            return

        index = plan['capture_index_base'] if is_resume else 0
        last_progress = 0
        checkpoint_interval_s = float(cfg['consumer'].get('checkpoint_interval_s', 60))
        last_checkpoint_wall = time.monotonic()
        native_finished_wall = None
        pending_at_native_finish = None
        observations = (root / 'pipeline-observations.jsonl').open('a' if is_resume else 'w', encoding='utf-8')
        max_in_flight = cfg['consumer']['max_in_flight']

        while True:
            if shutil.disk_usage(root).free < 5 * 1024**3:
                raise RuntimeError('Less than 5 GiB free; recording stopped explicitly, no silent frame loss')
            packet = native / 'spool' / f'{index:09d}.pkt'
            if native_finished_wall is None and process.poll() is not None:
                native_report = read_capture_ack(native / 'native-world.json')
                if native_report['status'] != 'completed' or process.returncode != 0:
                    raise RuntimeError(native_report.get('error', 'Native world failed'))
                native_finished_wall = time.monotonic() - started
                pending_at_native_finish = native_report['captures'] - consumer.committed
                show_progress('模擬與擷取', duration, duration)
            if packet.exists() and consumer.in_flight < max_in_flight:
                if a.writer_delay:
                    time.sleep(a.writer_delay)
                if a.fixture_dir is not None and index < a.keep_packets:
                    link_or_copy(packet, a.fixture_dir.resolve() / 'packets' / f'{index:09d}.pkt')
                consumer.submit(packet)
                index += 1
            elif process.poll() is not None:
                native_report = read_capture_ack(native / 'native-world.json')
                if native_report['status'] != 'completed' or process.returncode != 0:
                    raise RuntimeError(native_report.get('error', 'Native world failed'))
                if consumer.committed == native_report['captures']:
                    break
                time.sleep(.01)
            else:
                time.sleep(.005)
            consumer.poll()
            now = time.monotonic()
            if now - last_checkpoint_wall >= checkpoint_interval_s:
                consumer.checkpoint()
                last_checkpoint_wall = now
            if now - last_progress > 1 and (native / 'progress.json').exists():
                progress = read_capture_ack(native / 'progress.json')
                progress['wall_s'] = now - started
                progress['consumed_captures'] = consumer.committed
                consumer.advance_map(progress['elapsed_s'])
                observations.write(json.dumps(dict(wall_s=progress['wall_s'], world_elapsed_s=progress['elapsed_s'], native_captures=progress.get('captures', 0), consumed_captures=consumer.committed, native_alive=process.poll() is None)) + '\n')
                observations.flush()
                atomic_json(root / 'world/progress.json', progress)
                last_progress = now
                if native_finished_wall is None:
                    show_progress('模擬與擷取', progress['elapsed_s'], duration, f"影像 {consumer.committed}/{progress.get('captures', 0)} 張")
                else:
                    show_progress('處理剩下的影像', consumer.committed - native_report['captures'] + pending_at_native_finish, pending_at_native_finish)
                atomic_json(native / 'consumer-progress.json', dict(consumed_captures=consumer.committed))

        consumer.drain()
        drained_wall = time.monotonic() - started
        if pending_at_native_finish:
            show_progress('處理剩下的影像', 1, 1)
        observations.close()
        out.close()
        err.close()

        if a.fixture_dir is not None:
            f_dir = a.fixture_dir.resolve()
            copied_packets = len(list((f_dir / 'packets').glob('*.pkt')))
            first_cam = scenario['observers'][0]['camera']
            f_meta = dict(source_run=str(root), packets=copied_packets, scenario_id=scenario['scenario_id'],
                          objects=len(scenario['objects']), observers=len(scenario['observers']), fps=scenario['fps'],
                          width=first_cam['width'], height=first_cam['height'], program_version=version)
            atomic_json(f_dir / 'fixture.json', f_meta)

        atomic_json(root / 'world/progress.json', dict(status='finalizing', elapsed_s=duration, total_s=duration, phase='finalizing videos and automatic map', wall_s=drained_wall))
        capture = consumer.finish()
        from tools.filter_orbit_usable import apply as keep_orbit_usable
        orbit_filter = keep_orbit_usable(root, cfg['trigger']['min_lit_frames'], min_visible_pixels=cfg['trigger']['min_visible_pixels'])
        from tools.unclear_filter import apply as unclear_filter_apply
        unclear_res = unclear_filter_apply(root, cfg['unclear'])
        from tools.augment_measurements import augment
        truth_aug = augment(root)
        from adapter.context_events import rendered_pair_events
        ce_list = rendered_pair_events(root, min_visible_pixels=cfg['trigger']['min_visible_pixels'], merge_gap_frames=2 * cfg['trigger']['pad_frames'])
        capture = read(root / 'capture/manifest.json')
        capture['context_events'] = ce_list
        capture['context_event_definition'] = '每個觀測者 × 每個目標一個事件，可見 = pixels >= min_visible_pixels，間隔大於 merge_gap_frames 切開；錄影資料夾仍是每台相機一個，directories 指向所在資料夾'
        atomic_json(root / 'capture/manifest.json', capture)
        from tools.verify_streaming_events import verify
        validation = verify(root)
        atomic_json(root / 'validation.json', validation)
        wall = time.monotonic() - started
        timing.update(status='completed', end_utc=datetime.now(timezone.utc).isoformat(), total_wall_s=wall)
        atomic_json(root / 'timing.json', timing)

        last_frame = round(duration * scenario['fps']) - 1
        if is_resume:
            restart = plan['restart_frame']
            rstate_file = root / 'resume-state.json'
            if rstate_file.is_file():
                try:
                    rstate = json.loads(rstate_file.read_text(encoding='utf-8'))
                    resume_count = rstate.get('resume_count', 0) + 1
                    segments = rstate.get('segments', [])
                except Exception:
                    resume_count = 1
                    segments = []
            else:
                resume_count = 1
                segments = []
            if segments:
                segments[-1]['end_frame'] = restart - 1
            else:
                segments = [dict(start_frame=0, end_frame=restart - 1)]
            segments.append(dict(start_frame=restart, end_frame=last_frame))
            resume_plans = rstate.get('resume_plans', []) if rstate_file.is_file() else []
            resume_plans.append(dict(
                resume_number=resume_count,
                restart_frame=restart,
                warmup_start_frame=plan['warmup_start_frame'],
                capture_index_base=plan['capture_index_base'],
                discard_events_count=len(plan.get('discard_events', [])),
                keep_events_count=len(plan.get('keep_events', [])),
            ))
            atomic_json(root / 'resume-state.json', dict(
                resume_count=resume_count,
                segments=segments,
                resume_plans=resume_plans,
            ))
        else:
            resume_count = 0
            segments = [dict(start_frame=0, end_frame=last_frame)]
            resume_plans = []
            atomic_json(root / 'resume-state.json', dict(
                resume_count=resume_count,
                segments=segments,
                resume_plans=resume_plans,
            ))

        phys = physical_summary(scenario)
        report_precompute_wall = 0.0
        if not is_resume and report:
            report_precompute_wall = report['wall_s']
        elif (native / 'manifest.json').is_file():
            try:
                report_precompute_wall = read(native / 'manifest.json').get('wall_s', 0.0)
            except Exception:
                pass

        inputs = {name: sha256_file(path) for name, path in (('scenario', root / 'scenario.json'), ('trajectory.bin', native / 'trajectory.bin'), ('world.json', native / 'world.json'), ('scene.json', native / 'scene.json'))}

        summary = dict(
            status='completed', recording_complete=True, requested_duration_s=duration, elapsed_world_s=native_report['elapsed_s'],
            observers=len(scenario['observers']), population=len(scenario['objects']), events=len(capture['events']),
            per_camera_events=len(capture['events']), context_events=len(ce_list),
            run_config=cfg, run_config_sha256=cfg_sha, run_config_path=str(a.config.resolve()) if a.config else None, run_config_copy='run-config.json' if (root / 'run-config.json').is_file() else None,
            consumer=capture.get('consumer'), unclear_filter=unclear_res, native_session=native_report,
            total_wall_s=wall, simulation_seconds_per_wall_second=duration / wall,
            camera_profile=phys['camera_profile'], target_physical=phys['target_physical'], truth_columns=truth_aug,
            speed_acceptance_scope='world advancement while no capture is activated and native capture queues are idle',
            capture_inactive_speed_x=native_report.get('capture_inactive_speed_x'),
            capture_inactive_speed_greater_than_one=native_report.get('capture_inactive_speed_greater_than_one'),
            native_finished_at_wall_s=native_finished_wall, consumer_drained_at_wall_s=drained_wall, captures_pending_when_native_finished=pending_at_native_finish,
            trajectory_precompute_wall_s=report_precompute_wall, artifact_validation_passed=True, asynchronous_gpu_readback=True,
            world_waits_for_per_frame_ack=False, world_clock_throttled_on_recording_backpressure=native_report.get('backpressure_ticks', 0) > 0,
            writer_delay_test_s=a.writer_delay, program_version=version, input_sha256=inputs, padding_frames=cfg['trigger']['pad_frames'],
            orbit_usable_filter={k: v for k, v in orbit_filter.items() if k != 'rejected_events'}, trigger='oracle (renderer instance mask)', world_map=capture['world_map'], timing=timing,
            resume_count=resume_count, segments=segments, resume_plans=resume_plans)
        atomic_json(root / 'manifest.json', summary)
        atomic_json(root / 'world/progress.json', dict(status='completed', elapsed_s=duration, total_s=duration, wall_s=wall))
        print(json.dumps(summary))
    except Exception as error:
        if consumer:
            consumer.close()
        if accepted:
            timing.update(status='failed', end_utc=datetime.now(timezone.utc).isoformat(), total_wall_s=time.monotonic() - started)
            atomic_json(root / 'timing.json', timing)
            atomic_json(root / 'manifest.json', dict(status='failed', recording_complete=False, error=dict(type=type(error).__name__, message=str(error)), timing=timing))
            try:
                failed_progress = read(root / 'world/progress.json')
            except Exception:
                failed_progress = dict(elapsed_s=0, total_s=duration)
            failed_progress.update(status='failed', error=str(error))
            (root / 'world').mkdir(exist_ok=True)
            atomic_json(root / 'world/progress.json', failed_progress)
        evidence = root
        if not accepted:
            evidence = root / '_refused' / f'{root.name}-refused-{datetime.now():%Y%m%d-%H%M%S-%f}'
            evidence.mkdir(parents=True)
            atomic_json(evidence / 'command.json', command)
        try:
            (evidence / 'runner-error.txt').write_text(traceback.format_exc(), encoding='utf-8')
        except Exception:
            pass
        try:
            from tools.write_bug_report import write_report
            write_report(evidence, out_root=a.bug_report_dir)
        except Exception as report_err:
            print(f"Warning: failed to generate BUG.md: {report_err}", file=sys.stderr)
        raise
    finally:
        if process and process.poll() is None:
            process.kill()
            process.wait()
        if consumer:
            consumer.close()
        if lock_acquired:
            release_lock(root)


if __name__ == '__main__':
    main()
