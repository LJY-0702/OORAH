"""M16/M17 acceptance of shared truth, selected views, rotation and crossing."""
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


def inspect(output,expected_views,expected_frames):
    manifest=read(output/'manifest.json');validate(manifest,'run',output)
    assert manifest['status']=='completed' and manifest['actual_frames_by_observer']=={identity:expected_frames for identity in expected_views}
    sync=read(output/'synchronization.json')
    assert sync['observer_ids']==expected_views and sync['frame_count']==expected_frames
    assert sync['worldstate_sha256']==sha256(output/'worldstate.jsonl')
    world=lines(output/'worldstate.jsonl');assert len(world)==expected_frames
    observations={};views={};runtime_hashes=set();label_maps=[]
    for identity in expected_views:
        records=lines(output/sync['observations_by_observer'][identity])
        assert len(records)==expected_frames
        inputs=output/'inputs' if len(expected_views)==1 else output/'inputs'/identity
        labels={instance:int(label) for label,instance in read(inputs/'id-map.json').items()}
        label_maps.append(labels)
        for index,(frame,truth) in enumerate(zip(records,world)):
            assert frame['frame_index']==index and frame['timestamp_s']==truth['timestamp_s']==index/frame['fps']
            assert frame['observer_id']==identity and frame['epoch_utc']==truth['epoch_utc']
            observer=next(item['state'] for item in truth['observers'] if item['observer_id']==identity)
            assert frame['inputs']['observer_navigation_state']==frame['truth']['observer_world_state']==observer
            expected={item['instance_id']:item for item in truth['objects']}
            assert {item['instance_id'] for item in frame['truth']['targets']}==set(expected)
            for target in frame['truth']['targets']:
                assert target['exists']==expected[target['instance_id']]['exists'] is True
                assert target['world_state']==expected[target['instance_id']]['state']
                assert target['mask_value']==labels[target['instance_id']]
        replay=read(output/'rendered'/identity/'manifest.json')
        assert replay['status']=='success' and len(replay['frames'])==expected_frames
        video=replay['video'];assert video['frame_count']==len(video['decoded_frame_sha256'])==expected_frames
        assert Fraction(video['fps'])==30 and video['decoded_dimensions']==[512,512]
        runtime_hashes.add(replay['runtime_sha256'])
        observations[identity]=records
        views[identity]=dict(frames=expected_frames,video=f'rendered/{identity}/preview.mp4',video_sha256=sha256(output/'rendered'/identity/'preview.mp4'),
                             replay_seconds=replay['elapsed_seconds'],first_timestamp_s=records[0]['timestamp_s'],last_timestamp_s=records[-1]['timestamp_s'])
    assert len(runtime_hashes)==1
    assert all(labels==label_maps[0] for labels in label_maps)
    combined=lines(output/'annotations.jsonl')
    expected_order=[(index,identity) for index in range(expected_frames) for identity in sorted(expected_views)]
    assert [(frame['frame_index'],frame['observer_id']) for frame in combined]==expected_order
    per_view={(frame['frame_index'],identity):frame for identity,frames in observations.items() for frame in frames}
    assert all(frame==per_view[(frame['frame_index'],frame['observer_id'])] for frame in combined)
    assert all((output/'packages'/identifier/'LICENSE.txt').is_file() for identifier in manifest['loaded_model_ids'])
    environment=read(output/'environment.json')
    assert len(environment['frames'])==len(expected_views)*expected_frames
    assert {(frame['observer_id'],frame['frame_index']) for frame in environment['frames']}=={(identity,index) for identity in expected_views for index in range(expected_frames)}
    for index in range(expected_frames):
        states=[frame for frame in environment['frames'] if frame['frame_index']==index]
        assert len({(frame['timestamp_s'],frame['earth_rotation_angle_rad']) for frame in states})==1
    # Geometry depth/photometry are already separate evidence; do not re-run them.
    summary=dict(output=str(output),worldstate_sha256=sync['worldstate_sha256'],runtime_sha256=next(iter(runtime_hashes)),instance_ids=sync['instance_ids'],views=views)
    return world,observations,summary


def project(frame,target):
    camera=frame['truth']['camera'];matrix=camera['T_camera_from_world_m'];position=target['world_state']['position_m']
    point=[sum(matrix[i][j]*position[j] for j in range(3))+matrix[i][3] for i in range(3)]
    assert point[2]>0
    return camera['K'][0][0]*point[0]/point[2]+camera['K'][0][2]


def verify(rotation_output,crossing_output,selection_output):
    world,observations,rotating=inspect(rotation_output,['observer-1','observer-2','observer-3'],300)
    angles=[]
    for previous,current in zip(world,world[1:]):
        qa=previous['objects'][0]['state']['quaternion_body_to_world_xyzw'];qb=current['objects'][0]['state']['quaternion_body_to_world_xyzw']
        angles.append(2*math.acos(min(1,abs(sum(a*b for a,b in zip(qa,qb))))))
    total=sum(angles);expected=.55*299/30
    assert abs(total-expected)<1e-6,(total,expected)
    target_id=world[0]['objects'][0]['instance_id']
    shape_variation={}
    for identity,frames in observations.items():
        boxes=[frame['truth']['targets'][0]['visible_bbox_xyxy'] for frame in frames]
        assert all(box is not None for box in boxes)
        sizes=[(box[2]-box[0],box[3]-box[1]) for box in boxes]
        variation=max(max(size[i] for size in sizes)-min(size[i] for size in sizes) for i in range(2))
        assert variation>=5,(identity,variation)
        shape_variation[identity]=variation
    assert len({tuple(frame[0]['truth']['observer_world_state']['position_m']) for frame in observations.values()})==3
    rotating.update(instance_id=target_id,accumulated_rotation_rad=total,expected_rotation_rad=expected,visible_bbox_extent_change_pixels=shape_variation)
    crossing_world,observations,crossing=inspect(crossing_output,['observer-1'],300)
    frames=observations['observer-1'];differences=[];minimum_distance=float('inf')
    for frame in frames:
        targets=sorted(frame['truth']['targets'],key=lambda item:item['instance_id'])
        differences.append(project(frame,targets[0])-project(frame,targets[1]))
        minimum_distance=min(minimum_distance,math.dist(targets[0]['world_state']['position_m'],targets[1]['world_state']['position_m']))
    assert differences[0]<-20 and differences[-1]>20,differences[::299]
    crossing_index=min(range(300),key=lambda index:abs(differences[index]))
    assert 140<=crossing_index<=160 and abs(differences[crossing_index])<2
    for endpoint in [frames[0],frames[-1]]:
        targets=sorted(endpoint['truth']['targets'],key=lambda item:item['instance_id'])
        assert all(item['visible_pixel_count']>0 for item in targets)
        left=[(item['visible_bbox_xyxy'][0]+item['visible_bbox_xyxy'][2])/2 for item in targets]
        assert (left[0]<left[1])==(endpoint['frame_index']==0)
    assert minimum_distance>5
    crossing.update(first_last_center_x_difference_pixels=[differences[0],differences[-1]],crossing_frame=crossing_index,
                    crossing_time_s=frames[crossing_index]['timestamp_s'],minimum_center_spacing_m=minimum_distance,
                    endpoint_visible_pixels=[[item['visible_pixel_count'] for item in frame['truth']['targets']] for frame in [frames[0],frames[-1]]])
    _,_,selection=inspect(selection_output,['observer-1','observer-3'],1)
    return dict(status='passed',source_supported='Existing source references/assets retained; see SOURCE_CREDITS.md',
                inference='Synthetic close-range initial states and truth-based ideal pointing; no association algorithm or real-sensor accuracy claim',
                project_validated=dict(rotation_three_views=rotating,similar_objects_crossing=crossing,two_view_selection=selection),
                limitations=['512x512 acceptance; 1024x1024 five-case scale remains M19','Invisible targets retain truth; geometric visibility-reason classification remains M18'])


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ['rotation','crossing','selection','report']:parser.add_argument('--'+name,type=Path,required=True)
    args=parser.parse_args();result=verify(args.rotation.resolve(),args.crossing.resolve(),args.selection.resolve())
    args.report.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8');print(json.dumps(result))
