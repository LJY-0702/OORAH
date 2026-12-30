"""Controlled core-PBR roughness response, not a measured satellite BRDF."""
import argparse,json
from pathlib import Path
import numpy as np
from PIL import Image

def measure(root):
    frame=root/'frames/000000'
    im=np.asarray(Image.open(frame/'rgb_000000.png').convert('RGB'))
    mask=np.asarray(Image.open(frame/'instance_000000.png').convert('RGB'))[:,:,0]
    v=im[mask==1].mean(axis=1)
    return dict(mean=float(v.mean()),maximum=float(v.max()),pixels_above_4=int((v>4).sum()),
        pixels_above_half_peak=int((v>v.max()/2).sum()),target_pixels=int(len(v))),mask

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--smooth',type=Path,required=True);p.add_argument('--rough',type=Path,required=True);p.add_argument('--report',type=Path,required=True)
    a=p.parse_args();smooth,m=measure(a.smooth);rough,n=measure(a.rough)
    passed=np.array_equal(m,n) and rough['pixels_above_half_peak']>smooth['pixels_above_half_peak']*10 and smooth['maximum']>rough['maximum']
    report=dict(evidence_label='project-validated',passed=bool(passed),smooth=smooth,rough=rough,masks_identical=bool(np.array_equal(m,n)),
        scope='same geometry, normal, view, Sun and metal baseColor; roughness0 versus1 broadens reflection; LDR not linear radiometry or measured satellite BRDF')
    a.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8');print(json.dumps(report))
    if not passed:raise SystemExit('FAIL: roughness reference does not show expected narrow-to-broad reflection response')
