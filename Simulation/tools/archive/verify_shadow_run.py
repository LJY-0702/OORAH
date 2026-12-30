"""Bounded self-shadow run regression: clock, masks, truth and RHI evidence."""
import argparse,json,sys
from pathlib import Path
import numpy as np
from PIL import Image
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from tools.verify_persistent_world import verify
from tools.verify_p3_render import rows,stars

def check(output,baseline):
    report=verify(output)
    a,b=rows(output/'annotations.jsonl'),rows(baseline/'annotations.jsonl')
    maxima=[];changed=[]
    # Capability fields are recorded once at persistent scene initialization.
    capability=json.loads((output/'rendered/observer-1/frames/000000/manifest.json').read_text(encoding='utf-8'))
    for index,(ann,old) in enumerate(zip(a,b)):
        mask=np.asarray(Image.open(output/ann['truth']['mask_file']))[:,:,0]
        assert np.array_equal(mask,np.asarray(Image.open(baseline/old['truth']['mask_file']))[:,:,0])
        assert ann['truth']==old['truth'] and ann['inputs']['camera']==old['inputs']['camera']
        frame=output/f'rendered/observer-1/frames/{index:06d}'
        native=capability
        queued=json.loads((output/f'rendered/observer-1/queue/{index:06d}.json').read_text(encoding='utf-8'))
        assert queued['render_profile']['target_shadow_mode']=='raytraced_sun'
        assert native['target_shadow_mode']=='raytraced_sun' and native['ray_tracing_enabled']
        assert native['rgb_capture_ray_tracing'] and native['rhi_ray_tracing_supported']
        assert native['sun_shadow_cascades']==0 and native['contact_shadow_length']==0
        im=np.asarray(Image.open(frame/'rgb_000000.png'))[:,:,:3]
        prior=np.asarray(Image.open(baseline/old['inputs']['rgb_file']))[:,:,:3]
        target=im[mask>0];maxima.append(float((target.max(axis=1)<=4).mean()))
        changed.append(int(np.any(im!=prior,axis=2)[mask>0].sum()))
    report.update(evidence_label='project-validated',masks_identical_to_baseline=len(a),truth_and_camera_identical=True,
        max_target_nearblack_fraction=max(maxima),target_changed_pixels_by_frame=changed,
        scope='direct Sun target geometry shadows; Earthshine/Moon shadows, measured BRDF and sensor calibration pending')
    manifest=json.loads((output/'manifest.json').read_text(encoding='utf-8'))
    if manifest['catalogue_display_only']:
        samples=[stars(output,i) for i in (0,150,299)]
        assert all(s['isolated_visible_peaks']>=100 and s['max_error_px']<=1 for s in samples)
        report['rendered_star_checks']=samples
    return report

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);p.add_argument('--baseline',type=Path,required=True);p.add_argument('--report',type=Path,required=True)
    args=p.parse_args();report=check(args.output,args.baseline)
    args.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8');print(json.dumps({k:v for k,v in report.items() if k!='target_changed_pixels_by_frame'}))
