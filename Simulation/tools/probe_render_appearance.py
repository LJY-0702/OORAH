"""Replay frozen P2 states through the real live renderer, changing one setting.

Diagnostic output is not a physical trajectory or accepted training dataset.
"""
import argparse
import copy
import json
from pathlib import Path
import subprocess

import numpy as np
from PIL import Image


def probe(runtime, source, output, atmosphere=True, replacements=None):
    output.mkdir(parents=True, exist_ok=False)
    (output/'queue').mkdir()
    scene=json.loads(source.read_text(encoding='utf-8'))
    if not atmosphere:
        scene['render_profile']['atmosphere_enabled']=False
    if replacements:
        for obj in scene['objects']+scene['backgrounds']:
            name=Path(obj['package']).parent.name
            if name in replacements:
                obj['package']=str(Path(replacements[name]).resolve())
    scene['startup_min_lit_target_pixels']=0
    for i in range(2):
        frame=copy.deepcopy(scene)
        frame.update(frame_index=i, snapshot_id=f'frame-{i:06d}', timestamp_s=i/30)
        (output/f'queue/{i:06d}.json').write_text(json.dumps(frame),encoding='utf-8')
    (output/'live.json').write_text(json.dumps(dict(schema_version=1, expected_frames=2, fps=30)),encoding='utf-8')
    with (output/'stdout.log').open('wb') as stdout, (output/'stderr.log').open('wb') as stderr:
        result=subprocess.run([str(runtime.resolve()), '/Game/Runtime/BastionRuntime',
            f'-BastionLive={output.resolve()}', '-unattended', '-RenderOffscreen',
            '-nosound','-nosplash','-windowed'],cwd=runtime.resolve().parent,
            stdout=stdout,stderr=stderr,timeout=120,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:
        raise RuntimeError(f'Native probe failed: {output}/native-session.json')
    images=[]; masks=[]; measurements=[]
    for i in range(2):
        folder=output/f'frames/{i:06d}'
        rgb=np.asarray(Image.open(folder/'rgb_000000.png').convert('RGB'))
        mask=np.asarray(Image.open(folder/'instance_000000.png').convert('RGB'))[:,:,0]
        target=rgb[mask>0]
        measurements.append(dict(frame_index=i,target_pixels=int(len(target)),
            mean_target_rgb=float(target.mean()) if len(target) else None,
            target_nearblack_fraction=float((target.max(axis=1)<=4).mean()) if len(target) else None,
            surface_samples=[dict(xy=[x,y],rgb=rgb[y,x].tolist()) for x,y in [(200,120),(260,120),(120,800),(100,550)] if y<rgb.shape[0] and x<rgb.shape[1]]))
        images.append(rgb);masks.append(mask)
    report=dict(evidence_label='project-validated',scope='two repeated frozen states; diagnostic, no dynamics',
        source=str(source.resolve()),atmosphere=scene.get('render_profile',{}).get('atmosphere_enabled',False),frames=measurements,
        same_state_max_rgb_delta=int(np.abs(images[1].astype(int)-images[0].astype(int)).max()),
        same_state_changed_rgb_pixels=int(np.any(images[0]!=images[1],axis=2).sum()),
        same_state_mask_identical=bool(np.array_equal(masks[0],masks[1])))
    (output/'appearance-probe.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime',type=Path,required=True)
    parser.add_argument('--scene',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--no-atmosphere',action='store_true')
    parser.add_argument('--replacements',type=Path)
    parser.add_argument('--require-readable-ocean',action='store_true',help='diagnostic display gate: selected blue patches >=32; not radiometry')
    args=parser.parse_args()
    report=probe(args.runtime,args.scene,args.output,not args.no_atmosphere,
        json.loads(args.replacements.read_text(encoding='utf-8')) if args.replacements else None)
    print(json.dumps(report))
    if args.require_readable_ocean and not all(s['rgb'][2]>=32 for s in report['frames'][0]['surface_samples'][:2]):
        raise SystemExit('FAIL: selected ocean patches are below the declared display gate (blue 32).')
