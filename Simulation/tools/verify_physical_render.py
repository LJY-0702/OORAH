"""Bounded acceptance of new geometry/camera seam and the actual first video."""
import argparse
import itertools
import json
import math
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from adapter.geometry import S,GLTF_TO_UE,UE_CAMERA_TO_CV,rotation,product,transpose,vector,rotator,object_pose,camera_pose
from replay.annotations import basis,camera_metadata
from replay.sequence import sha256
from contracts.validate import read,validate


def close_matrix(actual,expected,tolerance=1e-10):
    error=max(abs(a-b) for row1,row2 in zip(actual,expected) for a,b in zip(row1,row2))
    if error>tolerance: raise ValueError(f'Matrix reconstruction error {error}')
    return error


def hull(points):
    points=sorted(set(map(tuple,points)))
    def cross(o,a,b):return (a[0]-o[0])*(b[1]-o[1])-(a[1]-o[1])*(b[0]-o[0])
    lower=[];upper=[]
    for p in points:
        while len(lower)>1 and cross(lower[-2],lower[-1],p)<=0:lower.pop()
        lower.append(p)
    for p in reversed(points):
        while len(upper)>1 and cross(upper[-2],upper[-1],p)<=0:upper.pop()
        upper.append(p)
    return lower[:-1]+upper[:-1]


def projected_box(points,width,height):
    polygon=hull(points)
    pixels=[]
    for y in range(max(0,math.floor(min(p[1] for p in points))),min(height,math.ceil(max(p[1] for p in points)))):
        for x in range(max(0,math.floor(min(p[0] for p in points))),min(width,math.ceil(max(p[0] for p in points)))):
            center=(x+.5,y+.5)
            if all((b[0]-a[0])*(center[1]-a[1])-(b[1]-a[1])*(center[0]-a[0])>=-1e-9 for a,b in zip(polygon,polygon[1:]+polygon[:1])):
                pixels.append((x,y))
    if not pixels:return None
    return [min(p[0] for p in pixels),min(p[1] for p in pixels),max(p[0] for p in pixels)+1,max(p[1] for p in pixels)+1]


def verify(output,report_path):
    manifest=read(output/'manifest.json')
    validate(manifest,'run',output,True)
    scenario=read(output/'scenario.json')
    validate(scenario,'copied scenario',output,True)
    annotations=[json.loads(line) for line in (output/'annotations.jsonl').read_text(encoding='utf-8').splitlines()]
    world=[json.loads(line) for line in (output/'worldstate.jsonl').read_text(encoding='utf-8').splitlines()]
    if len(annotations)!=60 or len(world)!=60:raise ValueError('Expected 60 samples in the bounded demo')
    errors=[]
    # Native UE Euler reconstruction, including 90-degree singular and arbitrary axes.
    for q in [[0,0,0,1],[0,0,math.sqrt(.5),math.sqrt(.5)],[0,math.sqrt(.5),0,math.sqrt(.5)],[.5,.5,.5,.5],[-.2,.3,.4,math.sqrt(.71)]]:
        r=rotation(q)
        errors.append(close_matrix(transpose(basis(rotator(r))),r))
    model=read(ROOT/'model-packages/contract-cube/model.json')
    state=dict(position_m=[7000000,12,3],quaternion_body_to_world_xyzw=[.5,.5,.5,.5])
    nonidentity=json.loads(json.dumps(model))
    nonidentity['body_from_asset']=dict(translation_m=[.2,-.3,.4],quaternion_xyzw=[0,0,math.sqrt(.5),math.sqrt(.5)])
    origin=[6999990,0,0]
    pose=object_pose(state,nonidentity,origin)
    actor=transpose(basis(pose['rotation_deg']))
    for vertex in [[1,2,3],[-2,3,-4]]:
        loaded=vector(actor,vector(GLTF_TO_UE,vertex))
        actual=[loaded[i]+pose['position_m'][i] for i in range(3)]
        body=vector(rotation(nonidentity['body_from_asset']['quaternion_xyzw']),vertex)
        expected=vector(S,[state['position_m'][i]-origin[i]+vector(rotation(state['quaternion_body_to_world_xyzw']),[body[j]+nonidentity['body_from_asset']['translation_m'][j] for j in range(3)])[i] for i in range(3)])
        if max(abs(a-b) for a,b in zip(actual,expected))>1e-10:raise ValueError('Asset/body/local conversion mismatch')
    # Both pointing modes with a rotating observer and nonzero camera mount.
    definition=scenario['observers'][0]
    fixed=json.loads(json.dumps(definition['camera']))
    fixed['pointing']=dict(mode='inertial_fixed')
    initial=definition['initial_state']
    current=json.loads(json.dumps(initial));current['quaternion_body_to_world_xyzw']=[0,0,math.sqrt(.5),math.sqrt(.5)]
    local,meta=camera_pose(current,fixed,initial,{})
    errors.append(close_matrix([row[:3] for row in meta['T_camera_from_world_m'][:3]],transpose(product(rotation(initial['quaternion_body_to_world_xyzw']),rotation(fixed['body_from_camera']['quaternion_xyzw'])))))
    frame_scenes=[];box_error=0;camera_error=0
    for annotation,record in zip(annotations,world):
        validate(annotation,'observation')
        frame_index=record['frame_index']
        local_scene=read(output/'rendered'/definition['observer_id']/'inputs'/f'frame_{frame_index:06d}.json')
        frame_scenes.append(local_scene)
        native=camera_metadata(local_scene['camera'],512,512)
        origin=record['observers'][0]['state']['position_m']
        physical=annotation['truth']['camera']
        # Local UE T times S*(r-origin) must equal GCRF T times r.
        for point in [record['objects'][0]['state']['position_m'],[7000001,0,0]]:
            p=vector(S,[point[i]-origin[i] for i in range(3)])
            a=[sum(row[i]*p[i] for i in range(3))+row[3] for row in native['T_camera_from_world_m'][:3]]
            b=[sum(row[i]*point[i] for i in range(3))+row[3] for row in physical['T_camera_from_world_m'][:3]]
            camera_error=max(camera_error,max(abs(x-y) for x,y in zip(a,b)))
        target=annotation['truth']['targets'][0]
        if target['instance_id']!=1001 or target['mask_value']!=1 or not target['visible_pixel_count']:raise ValueError('Physical ID/visibility mismatch')
        if target['world_state']!=record['objects'][0]['state']:raise ValueError('Renderer changed world truth')
        rb=rotation(target['world_state']['quaternion_body_to_world_xyzw'])
        points=[]
        for vertex in itertools.product([-1,1],repeat=3):
            offset=vector(rb,vertex)
            worldpoint=[target['world_state']['position_m'][i]+offset[i] for i in range(3)]
            cv=[sum(row[i]*worldpoint[i] for i in range(3))+row[3] for row in physical['T_camera_from_world_m'][:3]]
            if cv[2]<=0:raise ValueError('Calibration cube crosses camera plane')
            k=physical['K']
            points.append([k[0][0]*cv[0]/cv[2]+k[0][2],k[1][1]*cv[1]/cv[2]+k[1][2]])
        expected=projected_box(points,512,512)
        error=max(abs(a-b) for a,b in zip(expected,target['visible_bbox_xyxy']))
        box_error=max(box_error,error)
    if camera_error>1e-7 or box_error>1:raise ValueError(f'Projection/camera discrepancy {camera_error} m, {box_error} px')
    rendered=read(output/'rendered'/definition['observer_id']/'manifest.json')
    if rendered['video']['frame_count']!=60:raise ValueError('Video count mismatch')
    summary=dict(status='passed',evidence_label='project-validated',scope='M11–M13 new coordinate/camera seam and physical cube video; not Earth/satellite realism',
                 frames=60,fps=30,duration_s=2,world_frame='GCRF',global_instance_id=1001,mask_value=1,
                 max_rotation_reconstruction_error=max(errors),max_camera_position_discrepancy_m=camera_error,max_projection_bbox_error_px=box_error,
                 projection_limit_px=1,nonidentity_asset_transform_checked=True,inertial_fixed_rotating_observer_checked=True,
                 ideal_target_lock_actual_video=True,frame_camera_changed=frame_scenes[0]['camera']!=frame_scenes[-1]['camera'],
                 video_sha256=sha256(output/'rendered'/definition['observer_id']/'preview.mp4'),
                 worldstate_sha256=sha256(output/'worldstate.jsonl'),run_manifest_sha256=sha256(output/'manifest.json'),
                 output=str(output.relative_to(ROOT.parent)).replace('\\','/'),renderer_rebuilt=False)
    report_path.write_text(json.dumps(summary,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(summary))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True);parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args();verify(args.output.resolve(),args.report)
