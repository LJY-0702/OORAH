"""Known occluder shadow check in final RGB; geometry fixes must not change masks."""
import argparse
import json
from pathlib import Path
import numpy as np
from PIL import Image


def measure(root,clear_x=80):
    path=root/'frames/000000'
    rgb=np.asarray(Image.open(path/'rgb_000000.png').convert('RGB')).mean(axis=2)
    mask=np.asarray(Image.open(path/'instance_000000.png').convert('RGB'))[:,:,0]
    # Camera at origin looks +X. Plane x=10, blocker x=8, ray direction
    # (1,1,0): shadow center y=2 -> pixel u=128+221.70*2/10=172.34.
    shadow=(slice(124,132),slice(168,176));clear=(slice(124,132),slice(clear_x,clear_x+8))
    if not np.all(mask[shadow]==1) or not np.all(mask[clear]==1):
        raise AssertionError('Reference regions must lie on visible receiver ID1')
    a,b=float(rgb[shadow].mean()),float(rgb[clear].mean())
    return dict(shadow_roi_mean=a,clear_roi_mean=b,shadow_to_clear_ratio=a/b),mask


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline',type=Path,required=True)
    parser.add_argument('--candidate',type=Path)
    parser.add_argument('--moved',type=Path,help='Same blocker moved to y=-2; original shadow ROI must become bright')
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    before,mask=measure(args.baseline)
    after,candidate=measure(args.candidate) if args.candidate else (before,mask)
    passed=before['shadow_to_clear_ratio']>.9 and after['shadow_to_clear_ratio']<.3 and np.array_equal(mask,candidate)
    report=dict(evidence_label='project-validated',passed=bool(passed),before=before,after=after,
        masks_identical=bool(np.array_equal(mask,candidate)),scope='known geometry cast shadow; not measured BRDF or real-sensor radiometry')
    if args.moved:
        moved,_=measure(args.moved,145)
        passed=passed and moved['shadow_to_clear_ratio']>.9
        report.update(moved=moved,passed=bool(passed))
    args.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report))
    if not passed:raise SystemExit('FAIL: independently predicted cast shadow missing or mask changed')
