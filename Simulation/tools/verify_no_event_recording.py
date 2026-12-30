"""A real inactive fleet camera must not create an encoder or MP4."""
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.live_world import run

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--scenario',type=Path,required=True);p.add_argument('--world',type=Path,required=True);p.add_argument('--runtime',type=Path,required=True);p.add_argument('--ffmpeg',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--report',type=Path,required=True)
    a=p.parse_args();records=[json.loads(row) for row in a.world.read_text(encoding='utf-8').splitlines()[:2]]
    result=run(a.scenario,a.runtime,a.ffmpeg,a.output,'satellite-02',shared_records=records,save_only_if_visible=True,startup_min_lit_target_pixels=0)
    detections=[json.loads(row) for row in (a.output/'detections.jsonl').read_text(encoding='utf-8').splitlines()]
    assert result['status']=='completed' and result['video'] is None and result['encoder_started_before_frame'] is None
    assert all(not d['detected'] for d in detections) and not list(a.output.rglob('*.mp4'))
    report=dict(evidence_label='project-validated',passed=True,observer_id='satellite-02',captured_frames=2,
        native_scene_initializations=result['native_session']['scene_initializations'],encoder_started=False,mp4_count=0,
        scope='real native inactive-view control; source shared 50-satellite/10-target orbital world')
    a.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8');print(json.dumps(report))
