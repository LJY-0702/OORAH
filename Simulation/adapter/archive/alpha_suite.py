"""Independent case dispatch; failed cases stay failed and later cases proceed."""
import argparse
import json
from pathlib import Path
import sys
import time
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.physical_replay import generate
from replay.sequence import write_json


def suite(scenarios,runtime,ffmpeg,output,timeout=1800):
    output=Path(output).resolve();output.mkdir(parents=True,exist_ok=False)
    manifest=dict(schema_version=1,status='running',cases=[],started_at_unix=time.time())
    write_json(output/'suite.json',manifest)
    started=time.monotonic()
    for index,path in enumerate(scenarios):
        case_started=time.monotonic();folder=output/f'{index+1:02d}-{Path(path).stem}'
        print(json.dumps(dict(stage='case_started',case_index=index+1,total_cases=len(scenarios),scenario=str(path),output=str(folder))),flush=True)
        try:
            result=generate(path,None,runtime,ffmpeg,folder,timeout)
            item=dict(scenario=str(path),output=str(folder.relative_to(output)),status=result['status'],
                      expected_frame_count=result['expected_frame_count'],actual_frames_by_observer=result['actual_frames_by_observer'],errors=[])
        except Exception as error:
            detail=getattr(error,'detail',dict(code='case_failed',location=str(folder),cause=str(error)))
            item=dict(scenario=str(path),output=str(folder.relative_to(output)),status='failed',errors=[detail])
        item['elapsed_seconds']=round(time.monotonic()-case_started,3);manifest['cases'].append(item)
        manifest['elapsed_seconds']=round(time.monotonic()-started,3)
        write_json(output/'suite.json',manifest)
        print(json.dumps(dict(stage='case_finished',case_index=index+1,**item)),flush=True)
    manifest['status']='completed' if all(item['status']=='completed' for item in manifest['cases']) else 'failed'
    write_json(output/'suite.json',manifest)
    return manifest


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario',type=Path,action='append',required=True)
    for key in ('runtime','ffmpeg','output'):parser.add_argument('--'+key,type=Path,required=True)
    parser.add_argument('--timeout',type=float,default=1800)
    args=parser.parse_args()
    result=suite(args.scenario,args.runtime,args.ffmpeg,args.output,args.timeout)
    print(json.dumps(dict(status=result['status'],cases=len(result['cases']),elapsed_seconds=result['elapsed_seconds'])))
    if result['status']!='completed':raise SystemExit(2)
