"""Verify synchronized P3 appearance and true-catalogue display after rendering."""
import argparse
import json
import math
from pathlib import Path
import sys
import numpy as np
from PIL import Image

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from tools.verify_persistent_world import verify


def rows(path):
    return [json.loads(x) for x in path.read_text(encoding='utf-8').splitlines() if x.strip()]


def stars(run,index):
    ann=rows(run/'annotations.jsonl')[index]
    camera=ann['inputs']['camera'];K=np.asarray(camera['K']);R=np.asarray(camera['T_camera_from_world_m'])[:3,:3]
    data=np.load(run/f'environment/apparent/observer-1/{index:06d}/directions.npz')
    lookup={int(hip):d for hip,d in zip(data['hip'],data['apparent_direction_gcrs'])}
    selected=json.loads((run/'environment/apparent/observer-1/000000/render-stars/apparent-directions.json').read_text(encoding='utf-8'))['stars']
    projected=[]
    for star in selected:
        d=R@lookup[star['hip']]
        if d[2]>0:
            p=K@(d/d[2]);projected.append((star['hip'],p[:2]))
    xy=np.asarray([x[1] for x in projected])
    im=np.asarray(Image.open(run/ann['inputs']['rgb_file']).convert('RGB')).mean(axis=2)
    mask=np.asarray(Image.open(run/ann['truth']['mask_file']).convert('RGB'))[:,:,0]
    results=[]
    for j,(hip,(x,y)) in enumerate(projected):
        # This demo's Earth is left of x450. Restrict to unobscured space and
        # isolated sources, because blended-source centroids are not star centers.
        if not (450<x<1015 and 8<y<1015):continue
        distances=np.linalg.norm(xy-[x,y],axis=1);distances[j]=np.inf
        if distances.min()<8:continue
        ix,iy=int(x),int(y);patch=im[iy-2:iy+3,ix-2:ix+3]
        bg=np.median([im[iy,ix-5],im[iy,ix+5],im[iy-5,ix],im[iy+5,ix]])
        if patch.max()-bg<20 or mask[iy-2:iy+3,ix-2:ix+3].max()>0:continue
        weights=np.maximum(0,patch-bg-2)
        yy,xx=np.mgrid[iy-2:iy+3,ix-2:ix+3]
        cx=float(((xx+.5)*weights).sum()/weights.sum());cy=float(((yy+.5)*weights).sum()/weights.sum())
        results.append(dict(hip=hip,expected_xy=[float(x),float(y)],centroid_xy=[cx,cy],error_px=math.hypot(cx-x,cy-y)))
    if len(results)<50 or max(x['error_px'] for x in results)>1:
        raise AssertionError('Isolated bright catalogue stars fail the one-pixel image check')
    return dict(frame_index=index,isolated_visible_peaks=len(results),max_error_px=max(x['error_px'] for x in results),
        median_error_px=float(np.median([x['error_px'] for x in results])),examples=results[:5],
        limitations='Isolated contrast>=20, separation>=8px in this demo space region; not blended/faint sources or calibrated PSF')


def main(args):
    scientific=verify(args.science.resolve());display=verify(args.display.resolve())
    science=rows(args.science/'annotations.jsonl');shown=rows(args.display/'annotations.jsonl');old=rows(args.baseline/'annotations.jsonl')
    counts=[];old_counts=[];unchanged=0;profile_lights=[]
    for i,(a,b,c) in enumerate(zip(science,shown,old)):
        if a['inputs']['camera']!=b['inputs']['camera'] or a['truth']['targets']!=b['truth']['targets']:
            raise AssertionError('Display brightness changed camera or target truth')
        path=a['truth']['mask_file']
        masks=[np.asarray(Image.open(root/path).convert('RGB'))[:,:,0] for root in [args.science,args.display,args.baseline]]
        if not (np.array_equal(masks[0],masks[1]) and np.array_equal(masks[0],masks[2])):
            raise AssertionError(f'Mask changed versus baseline at frame {i}')
        unchanged+=1
        for root,ann,destination in [(args.science,a,counts),(args.baseline,c,old_counts)]:
            rgb=np.asarray(Image.open(root/ann['inputs']['rgb_file']).convert('RGB'))
            pixels=rgb[masks[0]>0]
            destination.append(float((pixels.max(axis=1)<=4).mean()))
        meta=json.loads((args.science/f'rendered/observer-1/frames/{i:06d}/manifest.json').read_text(encoding='utf-8'))
        profile_lights.append(meta['earthshine_light_samples'])
    manifests=[json.loads((root/'manifest.json').read_text(encoding='utf-8')) for root in [args.science,args.display]]
    if not (manifests[0]['training_eligible'] and not manifests[1]['training_eligible'] and all(x==64 for x in profile_lights)):
        raise AssertionError('Lighting/display profile policy mismatch')
    rgb=np.asarray(Image.open(args.science/science[0]['inputs']['rgb_file']).convert('RGB'))
    ocean=[rgb[y,x].tolist() for x,y in [(200,120),(260,120)]]
    clouds=[rgb[y,x].tolist() for x,y in [(120,800),(100,550)]]
    if not (all(x[2]>=32 for x in ocean) and all(max(x)<250 for x in clouds)):
        raise AssertionError('Declared ocean/cloud display check failed')
    if max(counts)>.02 or counts[100]>=old_counts[100]:
        raise AssertionError('Target dark-face improvement not retained through full sequence')
    for i in [0,149,299]:
        p=Path(f'environment/apparent/observer-1/{i:06d}/directions.npz')
        a=np.load(args.science/p);b=np.load(args.display/p)
        if not np.array_equal(a['apparent_direction_gcrs'],b['apparent_direction_gcrs']):
            raise AssertionError('Catalogue display changed astrometric directions')
    star_checks=[stars(args.display,i) for i in [0,149,299]]
    report=dict(evidence_label='project-validated',passed=True,science_sync=scientific,display_sync=display,
        masks_identical_to_m2x_baseline_frames=unchanged,earthshine_samples=64,
        target_max_nearblack_fraction_before=max(old_counts),target_max_nearblack_fraction_after=max(counts),
        frame100_nearblack_before=old_counts[100],frame100_nearblack_after=counts[100],
        readable_ocean_rgb=ocean,unclipped_cloud_rgb=clouds,star_position_checks=star_checks,
        catalogue_display_training_eligible=False,
        limitations=['Display checks and a grey spherical Lambert Earthshine approximation; not absolute sensor/BRDF validation',
            'Source NASA core PBR is an illustrative model; specularColorFactor unsupported; no texture images in this source',
            'Self-shadow, calibrated sensor response and true ocean/cloud BRDF remain unvalidated'])
    args.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k not in ('science_sync','display_sync','star_position_checks')}))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ['science','display','baseline','report']:parser.add_argument('--'+name,type=Path,required=True)
    main(parser.parse_args())
