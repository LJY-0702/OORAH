"""Measure actual running-world progress; never substitute scheduler-only timing."""
import argparse
import json
from pathlib import Path
import time


def sample(run):
    progress=json.loads((run/'world/progress.json').read_text(encoding='utf-8'))
    events=[]
    for path in (run/'capture/rendered/fleet/events').glob('*/event-*/manifest.json'):
        value=json.loads(path.read_text(encoding='utf-8'))
        events.append(dict(path=str(path),frames=value['video']['frame_count'],boundary_complete=value['boundary_complete']))
    return dict(wall_sample=time.monotonic(),progress=progress,events=events)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',type=Path,required=True)
    parser.add_argument('--seconds',type=float,default=60)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    if args.seconds<=0:parser.error('positive sample duration required')
    before=sample(args.run)
    deadline=time.monotonic()+args.seconds
    while time.monotonic()<deadline:time.sleep(min(1,max(0,deadline-time.monotonic())))
    after=sample(args.run)
    wall=after['wall_sample']-before['wall_sample']
    elapsed=after['progress']['elapsed_s']-before['progress']['elapsed_s']
    rate=elapsed/wall
    report=dict(evidence_kind='project-validated',scope='actual GMAT and native Unreal streaming run; this interval only, not full-month acceptance',
        run=str(args.run.resolve()),before=before,after=after,wall_seconds=wall,simulation_seconds=elapsed,
        simulation_seconds_per_wall_second=rate,
        native_captures=after['progress']['captures']-before['progress']['captures'],
        full_month_complete=after['progress']['elapsed_s']>=after['progress']['total_s'],
        inference_remaining_wall_days_at_sample_rate=(after['progress']['total_s']-after['progress']['elapsed_s'])/rate/86400 if rate>0 else None)
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k not in ('before','after')}),flush=True)


if __name__=='__main__':main()
