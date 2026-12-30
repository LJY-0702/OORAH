"""M18–M20 complete output acceptance; reads executed capture/video evidence."""
import argparse
import json
import math
from fractions import Fraction
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from contracts.validate import read,validate
from replay.sequence import sha256


def lines(path):return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


def longest_zero(values):
    maximum=current=0
    for value in values:
        current=current+1 if value==0 else 0;maximum=max(maximum,current)
    return maximum


def inspect(folder,expected_views):
    manifest=read(folder/'manifest.json');validate(manifest,'run',folder)
    assert manifest['status']=='completed' and manifest['validation_passed'] is True
    assert manifest['expected_frame_count']==300 and manifest['actual_frames_by_observer']=={v:300 for v in expected_views}
    sync=read(folder/'synchronization.json');world=lines(folder/'worldstate.jsonl')
    assert len(world)==300 and sync['observer_ids']==expected_views and sync['worldstate_sha256']==sha256(folder/'worldstate.jsonl')
    source=read(folder/'input-scenario.json')
    assert source['duration_s']==10 and source['fps']==30
    combined=lines(folder/'annotations.jsonl');assert len(combined)==300*len(expected_views)
    assert [(a['frame_index'],a['observer_id']) for a in combined]==sorted((a['frame_index'],a['observer_id']) for a in combined)
    views={};hashes=set()
    for identity in expected_views:
        observations=lines(folder/sync['observations_by_observer'][identity])
        replay=read(folder/'rendered'/identity/'manifest.json');video=replay['video']
        assert replay['status']=='success' and len(replay['frames'])==len(observations)==300
        assert video['frame_count']==len(video['decoded_frame_sha256'])==300
        assert Fraction(video['fps'])==30 and video['decoded_dimensions']==[1024,1024]
        assert (folder/'rendered'/identity/video['file']).is_file()
        hashes.add(replay['runtime_sha256']);labels={}
        for index,(observed,state) in enumerate(zip(observations,world)):
            validate(observed,f'{identity}/{index}')
            assert observed['frame_index']==state['frame_index']==index
            assert observed['timestamp_s']==state['timestamp_s']==index/30
            observer=next(o['state'] for o in state['observers'] if o['observer_id']==identity)
            assert observed['truth']['observer_world_state']==observed['inputs']['observer_navigation_state']==observer
            assert observed['inputs']['camera']['width']==observed['inputs']['camera']['height']==1024
            truths={o['instance_id']:o for o in state['objects']}
            assert {o['instance_id'] for o in observed['truth']['targets']}==set(truths)
            for target in observed['truth']['targets']:
                assert target['exists'] is truths[target['instance_id']]['exists'] is True
                assert target['world_state']==truths[target['instance_id']]['state']
                labels.setdefault(target['instance_id'],target['mask_value'])
                assert labels[target['instance_id']]==target['mask_value']
                bbox=target['visible_bbox_xyxy'];count=target['visible_pixel_count']
                if count==0:assert bbox is None
                else:assert bbox and 0<=bbox[0]<bbox[2]<=1024 and 0<=bbox[1]<bbox[3]<=1024
            frame=read(folder/'rendered'/identity/replay['frames'][index]['manifest'])
            assert frame['status']=='success' and frame['mask_palette_exact'] is True
            assert (folder/observed['inputs']['rgb_file']).is_file() and (folder/observed['truth']['mask_file']).is_file()
        views[identity]=dict(observations=observations,labels=labels,video=str(folder/'rendered'/identity/video['file']),
            replay_seconds=replay['elapsed_seconds'])
    assert len(hashes)==1
    assert all(v['labels']==views[expected_views[0]]['labels'] for v in views.values())
    return world,views,next(iter(hashes))


def verify(output):
    suite=read(output/'suite.json')
    expected=['rotation-alpha','crossing-alpha','partial-occlusion-alpha','occlusion-reappearance-alpha','fov-return-alpha']
    assert suite['status']=='completed' and len(suite['cases'])==5
    results={};runtime_hashes=set();data={}
    for name,item in zip(expected,suite['cases']):
        assert Path(item['scenario']).stem==name and item['status']=='completed'
        ids=['observer-1','observer-2','observer-3'] if name==expected[0] else ['observer-1']
        world,views,runtime_hash=inspect(output/item['output'],ids);runtime_hashes.add(runtime_hash)
        data[name]=(world,views)
        results[name]=dict(frames_per_observer=300,observer_ids=ids,videos={k:v['video'] for k,v in views.items()},
            replay_seconds={k:v['replay_seconds'] for k,v in views.items()})
    assert len(runtime_hashes)==1
    rotation=data['rotation-alpha'][0]
    q0=rotation[0]['objects'][0]['state']['quaternion_body_to_world_xyzw'];q1=rotation[-1]['objects'][0]['state']['quaternion_body_to_world_xyzw']
    assert abs(sum(a*b for a,b in zip(q0,q1)))<.99
    results['rotation-alpha']['attitude_changed']=True
    world,views=data['crossing-alpha'];observed=views['observer-1']['observations'];differences=[];separations=[]
    for record,truth in zip(observed,world):
        targets={t['instance_id']:t for t in record['truth']['targets']};separations.append(math.dist(truth['objects'][0]['state']['position_m'],truth['objects'][1]['state']['position_m']))
        # CV projection from world truth; do not infer crossing only from boxes.
        camera=record['inputs']['camera'];transform=camera['T_camera_from_world_m'];pixels=[]
        for identity in (4101,4102):
            p=targets[identity]['world_state']['position_m'];cv=[sum(r[i]*p[i] for i in range(3))+r[3] for r in transform[:3]]
            pixels.append(camera['K'][0][0]*cv[0]/cv[2]+camera['K'][0][2])
        differences.append(pixels[0]-pixels[1])
    assert differences[0]*differences[-1]<0 and min(separations)>2.5
    results['crossing-alpha'].update(projected_order_reversed=True,min_world_separation_m=min(separations))
    full=data['occlusion-reappearance-alpha'][1]['observer-1']['observations']
    counts=[next(t for t in r['truth']['targets'] if t['instance_id']==6101)['visible_pixel_count'] for r in full]
    assert counts[0]>0 and counts[-1]>0 and longest_zero(counts)>=10
    zero_reasons={next(t for t in r['truth']['targets'] if t['instance_id']==6101)['visibility_reason'] for r,n in zip(full,counts) if n==0}
    assert zero_reasons=={'occluded'}
    results['occlusion-reappearance-alpha'].update(longest_invisible_streak=longest_zero(counts),same_id_reappeared=True,
        reason_basis='frustum and mask inference, not an amodal silhouette measurement')
    part=data['partial-occlusion-alpha'][1]['observer-1']['observations']
    part_counts=[next(t for t in r['truth']['targets'] if t['instance_id']==5101)['visible_pixel_count'] for r in part]
    assert min(part_counts)>0 and part_counts[-1]<part_counts[0]*.8 and max(part_counts)<counts[0]*.95
    results['partial-occlusion-alpha'].update(min_visible_pixels=min(part_counts),max_visible_pixels=max(part_counts),visibility_decreased_without_disappearing=True)
    fov=data['fov-return-alpha'][1]['observer-1']['observations']
    fov_counts=[r['truth']['targets'][0]['visible_pixel_count'] for r in fov]
    assert fov_counts[0]>0 and fov_counts[-1]>0 and longest_zero(fov_counts)>=10
    assert any(r['truth']['targets'][0]['visibility_reason']=='out_of_view' for r in fov if r['truth']['targets'][0]['visible_pixel_count']==0)
    results['fov-return-alpha'].update(longest_invisible_streak=longest_zero(fov_counts),same_id_returned=True,pointing='body_fixed')
    failures=read(ROOT/'docs/validation/alpha-failures.json');assert failures['passed'] is True
    report=dict(evidence_label='project-validated',passed=True,checkpoint='D local functional alpha',output=str(output),
        total_observer_frames=2100,scene_count=5,runtime_sha256=next(iter(runtime_hashes)),results=results,
        failure_contract_report='Simulation/docs/validation/alpha-failures.json',
        limitations=['portable single entry/second Windows machine/release still M21–M24, not completed',
            'existing dynamics/environment/radiometric approximations and Hipparcos NC data condition retained',
            'occlusion explanation from projected bounds and exact visible mask is explicitly inference-labelled'])
    (ROOT/'docs/validation/local-alpha.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(passed=True,scenes=5,observer_frames=2100,runtime_sha256=report['runtime_sha256'])))
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('output',type=Path)
    args=parser.parse_args();verify(args.output.resolve())
