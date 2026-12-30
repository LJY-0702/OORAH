"""Native rejection checks for malformed and changing HDR capture topology."""
import argparse,copy,hashlib,json,subprocess
from pathlib import Path

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--runtime',type=Path,required=True);p.add_argument('--scene',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--report',type=Path,required=True)
    a=p.parse_args();source=json.loads(a.scene.read_text(encoding='utf-8-sig'));results=[]
    for name in ('bad_type','bad_number','changed_topology'):
        folder=a.output/name;(folder/'queue').mkdir(parents=True,exist_ok=False)
        for i in range(2):
            scene=copy.deepcopy(source);scene.update(frame_index=i,snapshot_id=f'frame-{i:06d}',timestamp_s=i/30)
            scene['render_profile']['diagnostic_linear_hdr']='true' if name=='bad_type' else (1 if name=='bad_number' else i==0)
            (folder/f'queue/{i:06d}.json').write_text(json.dumps(scene),encoding='utf-8')
        (folder/'live.json').write_text(json.dumps(dict(schema_version=1,expected_frames=2,fps=30)),encoding='utf-8')
        with (folder/'stdout.log').open('wb') as stdout,(folder/'stderr.log').open('wb') as stderr:
            native=subprocess.run([str(a.runtime.resolve()),'/Game/Runtime/BastionRuntime',f'-BastionLive={folder.resolve()}',
                '-unattended','-RenderOffscreen','-nosound','-nosplash','-windowed'],cwd=a.runtime.resolve().parent,
                stdout=stdout,stderr=stderr,timeout=120,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        session=json.loads((folder/'native-session.json').read_text(encoding='utf-8'))
        assert native.returncode!=0 and session['status']=='failed'
        if name=='changed_topology':assert any(e['code']=='live_topology_changed' for e in session['errors'])
        else:assert any('diagnostic_linear_hdr' in e['location'] for e in session['errors'])
        results.append(dict(case=name,exit_code=native.returncode,session=session))
    report=dict(evidence_label='project-validated',passed=True,cases=results,runtime_sha256=hashlib.sha256(a.runtime.read_bytes()).hexdigest())
    a.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8');print(json.dumps(report))
