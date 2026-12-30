"""One command: incremental world, mask events, synchronized truth, automatic map."""
import argparse
import json
from pathlib import Path
import sys
import time
from datetime import datetime, timezone
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from adapter.population_stream import PopulationStream
from adapter.live_world import run, atomic_json


def main():
    started=time.monotonic()
    started_utc=datetime.now(timezone.utc)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--scenario',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--runtime',type=Path,required=True)
    p.add_argument('--ffmpeg',type=Path,required=True)
    p.add_argument('--days',type=float,default=5)
    p.add_argument('--duration',type=float,help='Bounded verification seconds, overrides days')
    p.add_argument('--timeout',type=float,default=30*86400)
    p.add_argument('--image-sidecar',action='store_true')
    a=p.parse_args();output=a.output.resolve()
    output.mkdir(parents=True,exist_ok=True)
    launch=output/'launch.json'
    if launch.is_file():
        launched=datetime.fromisoformat(json.loads(launch.read_text(encoding='utf-8-sig'))['process_start_utc'])
        startup_offset=max(0,(started_utc-launched).total_seconds())
        started_utc=launched
    else:startup_offset=0
    def timing(status):
        value=dict(status=status,start_utc=started_utc.isoformat(),end_utc=datetime.now(timezone.utc).isoformat() if status!='running' else None,
            total_wall_s=round(startup_offset+time.monotonic()-started,3),
            scope='process startup through world, rendering, event/video persistence, map generation and artifact validation')
        atomic_json(output/'timing.json',value)
        return value
    timing('running')
    stream=None
    try:
        stream=PopulationStream(a.scenario,output/'world',a.duration if a.duration is not None else a.days*86400)
        result=run(a.scenario,a.runtime,a.ffmpeg,output/'capture',timeout=a.timeout,
            startup_min_lit_target_pixels=0,mask_events=True,image_detector=a.image_sidecar,capture_stream=stream)
        from tools.verify_streaming_events import verify
        validation=verify(output)
        atomic_json(output/'validation.json',validation)
    except Exception as error:
        if stream is not None:stream.progress('failed')
        elapsed_timing=timing('failed')
        atomic_json(output/'manifest.json',dict(status='failed',elapsed_world_s=stream.elapsed if stream else 0,
            requested_duration_s=stream.duration if stream else (a.duration if a.duration is not None else a.days*86400),
            error=dict(type=type(error).__name__,message=str(error)),recording_complete=False,month_coverage_verified=False,
            total_wall_s=elapsed_timing['total_wall_s'],timing=elapsed_timing))
        raise
    elapsed_timing=timing('completed')
    summary=dict(status=result['status'],elapsed_world_s=stream.elapsed,requested_duration_s=stream.duration,
        population=stream.n,observer_count=len(stream.scenario['observers']),
        observed_camera_ids=sorted(stream.last_capture),events=len(result['events']),
        complete_events=sum(e['boundary_complete'] for e in result['events']),
        scene_initializations=result['native_session']['scene_initializations'],
        world_map=result['world_map'],mask_trigger=True,ai_controls_recording=False,
        wall_s=result['elapsed_wall_s'],total_wall_s=elapsed_timing['total_wall_s'],timing=elapsed_timing,
        requested_duration_generated=stream.elapsed>=(round(stream.duration*stream.fps)-1)/stream.fps,
        recording_complete=True,artifact_validation_passed=validation['passed'],
        month_coverage_verified=False,month_duration_generated=stream.duration>=30*86400 and stream.elapsed>=(round(stream.duration*stream.fps)-1)/stream.fps,
        coverage_limit='Conditional on conservative geometric scheduling; full-month dense native recall comparison not performed')
    atomic_json(output/'manifest.json',summary)
    print(json.dumps(summary))


if __name__=='__main__':main()
