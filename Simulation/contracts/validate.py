"""Offline schema plus physical/cross-field contract validation."""
import argparse
import hashlib
import json
import math
import struct
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'.setup-cache/schema-validator/installed'))
try:
    import fastjsonschema
except ImportError as error:
    raise SystemExit('Schema dependency missing; run Simulation/tools/Setup-ContractValidator.ps1') from error


class ContractError(Exception):
    def __init__(self,location,message):
        self.detail=dict(code='contract_invalid',location=str(location),cause=message,fix='Correct the indicated contract field; do not relabel legacy coordinates as GCRF.')
        super().__init__(message)


def parse_json(text,location):
    def unique(pairs):
        result={}
        for key,value in pairs:
            if key in result: raise ValueError(f'Duplicate JSON key {key}')
            result[key]=value
        return result
    try:
        return json.loads(text,object_pairs_hook=unique,
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError(f'Nonfinite JSON constant {value}')))
    except (OSError,ValueError) as error:
        raise ContractError(location,str(error)) from error


def read(path):
    try: return parse_json(Path(path).read_text(encoding='utf-8-sig'),path)
    except (OSError,UnicodeError) as error: raise ContractError(path,str(error)) from error


_validators={}
def validate(data,location='document',base_dir=None,check_files=False):
    def fail(field,message): raise ContractError(f'{location}#/{field}',message)
    def close(a,b): return abs(a-b)<=1e-8*max(1,abs(a),abs(b))
    def walk(value,path=''):
        if isinstance(value,float) and not math.isfinite(value): fail(path,'Expected finite number')
        if isinstance(value,dict):
            for key,item in value.items():
                new=f'{path}/{key}'.strip('/')
                if 'quaternion' in key and isinstance(item,list):
                    if len(item)!=4 or not all(isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v) for v in item) or abs(sum(v*v for v in item)-1)>1e-8:
                        fail(new,'Expected unit Hamilton xyzw quaternion; no automatic normalization')
                walk(item,new)
        elif isinstance(value,list):
            for index,item in enumerate(value): walk(item,f'{path}/{index}')
    walk(data)
    if check_files and base_dir is None: fail('','File validation requires document directory')
    kind=data.get('contract','').removeprefix('bastion.') if isinstance(data,dict) else ''
    if kind not in ('model','scenario','worldstate','observation','run','celestial_snapshot'): fail('contract','Expected named physical contract; legacy proof inputs need an explicit migration')
    if kind not in _validators:
        _validators[kind]=fastjsonschema.compile(read(ROOT/f'contracts/schemas/{kind}-1.schema.json'),use_default=False)
    try: _validators[kind](data)
    except fastjsonschema.JsonSchemaException as error:
        path='/'.join(str(part) for part in error.path[1:])
        fail(path,error.message)
    def unique(items,key,field):
        keys=[item[key] for item in items]
        if len(set(keys))!=len(keys): fail(field,f'Duplicate {key}')
        return set(keys)
    def safe_file(relative,field):
        if base_dir is None: fail(field,'File validation requires document directory')
        reference=Path(relative)
        path=(Path(base_dir)/reference).resolve()
        if reference.is_absolute() or not path.is_relative_to(Path(base_dir).resolve()): fail(field,'Model asset/notice must stay inside its package')
        if not path.is_file(): fail(field,f'Missing file {path}')
        return path
    if kind=='celestial_snapshot':
        from adapter.solar_system import validate_celestial_semantics
        try: validate_celestial_semantics(data)
        except ValueError as error: fail('',str(error))
    if kind=='model':
        matrix=data['inertia_kg_m2']
        scale=max(abs(v) for row in matrix for v in row)
        if not scale: fail('inertia_kg_m2','Inertia must be positive definite')
        a=[[v/scale for v in row] for row in matrix]
        if any(abs(a[i][j]-a[j][i])>1e-10 for i in range(3) for j in range(3)): fail('inertia_kg_m2','Inertia must be symmetric')
        l=[[0.0]*3 for _ in range(3)]
        for i in range(3):
            for j in range(i+1):
                value=a[i][j]-sum(l[i][k]*l[j][k] for k in range(j))
                if i==j:
                    if value<=0: fail('inertia_kg_m2','Inertia must be positive definite')
                    l[i][j]=math.sqrt(value)
                else: l[i][j]=value/l[j][j]
        if check_files:
            asset=safe_file(data['asset']['file'],'asset/file')
            if asset.suffix.lower()!='.glb' or hashlib.sha256(asset.read_bytes()).hexdigest()!=data['asset']['sha256']: fail('asset','Expected matching GLB SHA-256')
            blob=asset.read_bytes()
            if not 20<=len(blob)<=64*1024*1024 or struct.unpack_from('<III',blob)!=(0x46546c67,2,len(blob)): fail('asset','Expected bounded GLB 2.0 container')
            length,chunk=struct.unpack_from('<II',blob,12)
            try: gltf=json.loads(blob[20:20+length].decode('utf-8'))
            except (ValueError,UnicodeError): fail('asset','Invalid GLB JSON chunk')
            if chunk!=0x4e4f534a or data['asset']['mesh_index']>=len(gltf.get('meshes',[])): fail('asset','Missing requested GLB mesh')
            if gltf.get('skins') or gltf.get('animations') or any('uri' in item for key in ('buffers','images') for item in gltf.get(key,[])) or any(item.get('alphaMode','OPAQUE')!='OPAQUE' or item.get('doubleSided',False) for item in gltf.get('materials',[])): fail('asset','Contract scope is self-contained opaque static PBR GLB')
            safe_file(data['license']['notice_file'],'license/notice_file')
    if kind in ('scenario','worldstate'):
        ids=unique(data['objects'],'instance_id','objects')
        unique(data['observers'],'observer_id','observers')
        dynamics=data['dynamics']
        if (dynamics['mode']=='two_body_torque_free')!=(dynamics['integrator'] in ('RK4','GMAT_PrinceDormand78')): fail('dynamics','RK4 or GMAT_PrinceDormand78 required for two-body mode; given_samples for calibration')
        if kind=='scenario':
            packages=unique(data['model_packages'],'model_id','model_packages')
            if any(item['model_id'] not in packages for item in data['objects']): fail('objects','Undefined model reference')
            cameras=[item['camera'] for item in data['observers']]; own=[camera['fps'] for camera in cameras if 'fps' in camera]
            if ('fps' in data and own) or ('fps' not in data and len(own)!=len(cameras)): fail('fps','Expected either one fps for the world or one for every camera')
            if 'fps' in data and len({tuple(camera.get(key) for key in ('profile','width','height','horizontal_fov_deg','exposure_s','aperture_m')) for camera in cameras})>1:
                fail('fps','One fps for the world means equal cameras; a world of different cameras states fps for every camera')
            for fps in {data['fps']} if 'fps' in data else set(own):
                count=data['duration_s']*fps
                if not close(count,round(count)) or round(count)<1: fail('duration_s,fps','Duration*FPS must be a positive integer frame count')
            satellites={}
            for item in data['observers']:
                if satellites.setdefault(item.get('satellite_id',item['observer_id']),item['initial_state'])!=item['initial_state']: fail('observers/satellite_id','Cameras on one satellite must share its initial state')
            for observer in data['observers']:
                if observer.get('body_model_id') is not None and observer['body_model_id'] not in packages:fail('observers/body_model_id','Undefined observer body model reference')
                pointing=observer['camera']['pointing']
                if pointing['mode']=='ideal_target_lock' and pointing['target_instance_id'] not in ids: fail('observers','Target lock references undeclared instance')
            if check_files:
                for ref in data['model_packages']:
                    package_path=Path(ref['manifest'])
                    if package_path.is_absolute(): fail('model_packages','Use relocatable relative package references')
                    path=(Path(base_dir)/package_path).resolve()
                    package=read(path)
                    validate(package,path,path.parent,True)
                    if package['model_id']!=ref['model_id']: fail('model_packages','Expected model_id does not match package')
    if kind in ('worldstate','observation'):
        if not close(data['timestamp_s'],data['frame_index']/data['fps']): fail('timestamp_s','Timestamp must equal frame_index/FPS')
    if kind=='observation':
        inputs,truth=data['inputs'],data['truth']
        unique(truth['targets'],'instance_id','truth/targets')
        unique(truth['targets'],'mask_value','truth/targets')
        observer=truth['observer_world_state']
        if inputs['navigation_source']=='truth' and inputs['observer_navigation_state']!=observer: fail('inputs/observer_navigation_state','Oracle navigation must match observer truth')
        if inputs['navigation_source']=='truth' and inputs['camera']!=truth['camera']: fail('inputs/camera','Oracle navigation camera must match true camera')
        for camera_name,camera in [('inputs/camera',inputs['camera']),('truth/camera',truth['camera'])]:
            k=camera['K']; transform=camera['T_camera_from_world_m']
            if k[0][0]<=0 or k[1][1]<=0 or k[2]!=[0,0,1]: fail(camera_name,'Expected valid pinhole intrinsics')
            if transform[3]!=[0,0,0,1]: fail(camera_name,'Expected homogeneous rigid transform')
            r=[row[:3] for row in transform[:3]]
            if any(not close(sum(r[i][a]*r[j][a] for a in range(3)),1 if i==j else 0) for i in range(3) for j in range(3)): fail(camera_name,'Rotation must be orthonormal')
            determinant=sum(r[0][i]*(r[1][(i+1)%3]*r[2][(i+2)%3]-r[1][(i+2)%3]*r[2][(i+1)%3]) for i in range(3))
            if not close(determinant,1): fail(camera_name,'GCRF-to-CV rotation must have determinant +1')
        width,height=truth['camera']['width'],truth['camera']['height']
        for index,target in enumerate(truth['targets']):
            field=f'truth/targets/{index}'
            count,box=target['visible_pixel_count'],target['visible_bbox_xyxy']
            if (count==0)!=(box is None): fail(field,'Invisible targets require null visible box; visible targets require a box')
            if box is not None:
                x0,y0,x1,y1=box
                if not 0<=x0<x1<=width or not 0<=y0<y1<=height or count>(x1-x0)*(y1-y0): fail(field,'Invalid half-open visible box or count')
            if target['exists']:
                state=target['world_state']
                if state is None or any(target[key] is None for key in ('range_m','relative_position_world_m','relative_velocity_world_m_s','range_rate_m_s')): fail(field,'Existing targets retain hidden physical truth')
                dp=[a-b for a,b in zip(state['position_m'],observer['position_m'])]
                dv=[a-b for a,b in zip(state['velocity_m_s'],observer['velocity_m_s'])]
                distance=math.sqrt(sum(v*v for v in dp))
                if distance<=0: fail(field,'Zero range is outside optical target contract')
                rate=sum(a*b for a,b in zip(dp,dv))/distance
                if not close(distance,target['range_m']) or not close(rate,target['range_rate_m_s']) or any(not close(a,b) for a,b in zip(dp,target['relative_position_world_m'])) or any(not close(a,b) for a,b in zip(dv,target['relative_velocity_world_m_s'])): fail(field,'Distance/relative velocity/range rate disagree with world truth')
                if count>0 and target['visibility_reason']!='visible' or count==0 and target['visibility_reason'] in ('visible','not_present'): fail(field,'Visibility reason contradicts presence/count')
            elif any(target[key] is not None for key in ('world_state','range_m','relative_position_world_m','relative_velocity_world_m_s','range_rate_m_s')) or count or target['visibility_reason']!='not_present': fail(field,'Nonexistent targets have null physical state and no visible pixels')
    if kind=='run':
        for key in ('required_model_ids','loaded_model_ids'):
            if len(set(data[key]))!=len(data[key]): fail(key,'Duplicate model ID')
        if data['status']=='completed' and (not data['validation_passed'] or data['errors'] or not set(data['required_model_ids'])<=set(data['loaded_model_ids']) or not data['actual_frames_by_observer'] or any(count!=data['expected_frame_count'] for count in data['actual_frames_by_observer'].values())):
            fail('status','Completed requires validation, all required models, all expected frames and no errors')
        if data['status']=='completed':
            if not any(item['kind']=='worldstate' for item in data['artifacts']): fail('artifacts','Completed requires worldstate artifact')
            for observer in data['actual_frames_by_observer']:
                artifacts=[item for item in data['artifacts'] if item['observer_id']==observer]
                if not {'rgb','mask','annotations','mp4'}<={item['kind'] for item in artifacts}: fail('artifacts','Observer lacks required image/annotation/video artifacts')
                for image_kind in ('rgb','mask'):
                    indices=[item['frame_index'] for item in artifacts if item['kind']==image_kind]
                    if sorted(indices,key=lambda value:-1 if value is None else value)!=list(range(data['expected_frame_count'])): fail('artifacts','Missing/duplicate image frame indices')
        if check_files:
            for item in data['artifacts']:
                path=safe_file(item['path'],'artifacts/path')
                if hashlib.sha256(path.read_bytes()).hexdigest()!=item['sha256']: fail('artifacts','Artifact hash mismatch')
    return data


def validate_sequence(records,scenario,location='sequence'):
    validate(scenario,'scenario')
    expected=round(scenario['duration_s']*scenario['fps'])
    if len(records)!=expected: raise ContractError(location,f'Expected exactly {expected} WorldState samples')
    object_ids={item['instance_id'] for item in scenario['objects']}
    observer_ids={item['observer_id'] for item in scenario['observers']}
    for index,record in enumerate(records):
        validate(record,f'{location}#line={index+1}')
        if record['contract']!='bastion.worldstate' or record['frame_index']!=index or record['scenario_id']!=scenario['scenario_id'] or record['epoch_utc']!=scenario['epoch_utc'] or record['fps']!=scenario['fps'] or record['dynamics']!=scenario['dynamics']:
            raise ContractError(f'{location}#line={index+1}','WorldState identity/time/dynamics disagree with scenario')
        if {item['instance_id'] for item in record['objects']}!=object_ids or {item['observer_id'] for item in record['observers']}!=observer_ids:
            raise ContractError(f'{location}#line={index+1}','WorldState entity set differs from scenario')
        if index==0:
            object_initial={item['instance_id']:item['initial_state'] for item in scenario['objects']}
            observer_initial={item['observer_id']:item['initial_state'] for item in scenario['observers']}
            for item in record['objects']:
                if not item['exists'] or item['state']!=object_initial[item['instance_id']]:
                    raise ContractError(f'{location}#line=1','Initial object state differs from scenario')
            for item in record['observers']:
                if item['state']!=observer_initial[item['observer_id']]:
                    raise ContractError(f'{location}#line=1','Initial observer state differs from scenario')
    return records


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file',type=Path)
    parser.add_argument('--check-files',action='store_true')
    parser.add_argument('--scenario',type=Path,help='Validate a complete WorldState JSONL sequence against this scenario')
    args=parser.parse_args()
    try:
        if args.file.suffix.lower()=='.jsonl':
            if args.scenario is None: raise ContractError(args.file,'WorldState JSONL requires --scenario for count and identity validation')
            try: lines=args.file.read_text(encoding='utf-8-sig').splitlines()
            except (OSError,UnicodeError) as error: raise ContractError(args.file,str(error)) from error
            records=[parse_json(line,f'{args.file}#line={index+1}') for index,line in enumerate(lines)]
            scenario=read(args.scenario)
            validate(scenario,args.scenario,args.scenario.parent,args.check_files)
            validate_sequence(records,scenario,args.file)
            print(json.dumps(dict(status='valid_contract',records=len(records),file=str(args.file))))
        else:
            data=read(args.file)
            validate(data,args.file,args.file.parent,args.check_files)
            print(json.dumps(dict(status='valid_contract',contract=data['contract'],file=str(args.file))))
    except ContractError as error:
        print(json.dumps(error.detail),file=sys.stderr)
        sys.exit(2)
