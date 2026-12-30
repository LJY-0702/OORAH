"""Malformed clock and missing required model must fail the actual live runtime."""
import argparse
import copy
import json
from pathlib import Path
import subprocess


def run(runtime,source,output):
    output.mkdir(parents=True,exist_ok=False)
    template=json.loads(source.read_text(encoding='utf-8'))
    template.update(frame_index=0,snapshot_id='frame-000000',timestamp_s=0)
    results=[]
    for case,expected in (('wrong_timestamp','live_time_mismatch'),('wrong_snapshot','live_time_mismatch'),('missing_required_model','file_unreadable')):
        folder=output/case
        (folder/'queue').mkdir(parents=True)
        scene=copy.deepcopy(template)
        if case=='wrong_timestamp':
            scene['timestamp_s']=1/30
        elif case=='wrong_snapshot':
            scene['snapshot_id']='frame-000001'
        else:
            scene['objects'][0]['package']=str((folder/'missing-package.json').resolve())
        (folder/'live.json').write_text(json.dumps(dict(schema_version=1,expected_frames=1,fps=30)),encoding='utf-8')
        (folder/'queue/000000.json').write_text(json.dumps(scene),encoding='utf-8')
        process=subprocess.run([str(runtime.resolve()),'/Game/Runtime/BastionRuntime',f'-BastionLive={folder.resolve()}',
            '-unattended','-RenderOffscreen','-nosound','-nosplash','-windowed'],cwd=runtime.resolve().parent,
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=90,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        result=json.loads((folder/'native-session.json').read_text(encoding='utf-8'))
        assert process.returncode!=0 and result['status']=='failed' and result['completed_frames']==0
        assert expected in [error['code'] for error in result['errors']],result
        results.append(dict(case=case,exit_code=process.returncode,native=result))
    return dict(evidence_label='project-validated',passed=True,cases=results)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime',type=Path,required=True)
    parser.add_argument('--scene',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    report=run(args.runtime,args.scene,args.output)
    args.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(passed=True,cases=len(report['cases']))))
