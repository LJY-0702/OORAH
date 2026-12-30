"""Check optional linear diagnostics without relabeling or replacing the world."""
import argparse,hashlib,json,sys
from pathlib import Path
import numpy as np
from PIL import Image
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from tools.verify_hdr_response import read_pfm

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--hdr',type=Path,required=True);p.add_argument('--default',type=Path,required=True);p.add_argument('--baseline-frame',type=Path,required=True);p.add_argument('--report',type=Path,required=True)
    p.add_argument('--runtime',type=Path,help='Actual binary used for both fresh diagnostic runs; hash is recorded')
    a=p.parse_args();cases=[]
    oldmask=np.asarray(Image.open(a.baseline_frame/'instance_000000.png').convert('RGB'))[:,:,0]
    for i in range(2):
        hdrdir=a.hdr/f'frames/{i:06d}';normal=a.default/f'frames/{i:06d}'
        m=np.asarray(Image.open(hdrdir/'instance_000000.png').convert('RGB'))[:,:,0]
        n=np.asarray(Image.open(normal/'instance_000000.png').convert('RGB'))[:,:,0]
        assert np.array_equal(m,n) and np.array_equal(m,oldmask)
        linear=read_pfm(hdrdir/'scene_linear_000000.pfm')
        assert linear.shape==(*m.shape,3) and np.isfinite(linear).all()
        h=json.loads((hdrdir/'manifest.json').read_text(encoding='utf-8'));d=json.loads((normal/'manifest.json').read_text(encoding='utf-8'))
        assert h['capture_actor_initializations']==3 and d['capture_actor_initializations']==2
        assert h['render_target_initializations']==3 and d['render_target_initializations']==2
        assert 'diagnostic_linear_hdr' not in d and not (normal/'scene_linear_000000.pfm').exists()
        rgb=np.asarray(Image.open(hdrdir/'rgb_000000.png').convert('RGB'));other=np.asarray(Image.open(normal/'rgb_000000.png').convert('RGB'))
        delta=abs(float(rgb[m>0].mean())-float(other[m>0].mean()))
        assert delta<1,'Optional diagnostic changed target mean by >=1 LDR code'
        cases.append(dict(frame_index=i,target_pixels=int((m>0).sum()),masks_identical=True,
            hdr_target_mean=float(linear[m>0].mean()),hdr_maximum=float(linear.max()),
            target_display_mean_delta=delta,default_has_no_extra_hdr_file=True))
    report=dict(evidence_label='project-validated',passed=True,frames=cases,
        scope='two frozen actual-world frames; target/Earth/Sun/star/Moon with same geometry, not a physical trajectory or absolute sensor calibration')
    if a.runtime:report['runtime_sha256']=hashlib.sha256(a.runtime.read_bytes()).hexdigest()
    a.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8');print(json.dumps(report))
