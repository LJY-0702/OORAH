"""Small coordinator: physical worker → local adapter → Shipping replay → physical labels."""
import argparse
import copy
import json
import re
import math
from pathlib import Path
import shutil
import sys
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from contracts.validate import ContractError, read, validate, validate_sequence
from dynamics.sequence import propagate
from dynamics.worker import VERSION
from adapter.environment import Environment
from adapter.observer import ObserverRenderer
from replay.sequence import sha256,write_json
from adapter.fsutil import link_or_copy


def generate(scenario_path,observer_id,runtime,ffmpeg,output,timeout=900):
    """Preserve a failed run even when input validation precedes simulation.

    Existing outputs remain protected; unwritable destinations report via the
    caller's error record because a local manifest cannot be persisted there.
    """
    output=Path(output).resolve();existed=output.exists()
    try:
        return _generate(scenario_path,observer_id,runtime,ffmpeg,output,timeout)
    except Exception as error:
        if not existed and not (output/'manifest.json').is_file():
            try:
                source=Path(scenario_path).resolve()
                try:payload=read(source) if source.is_file() else {}
                except ContractError:payload={}
                if not isinstance(payload,dict):payload={}
                def identity(value):return isinstance(value,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',value)
                sid=payload.get('scenario_id');sid=sid if identity(sid) else 'invalid-input'
                seed=payload.get('seed');seed=seed if type(seed) is int and 0<=seed<=4294967295 else None
                frames=0
                duration,fps=payload.get('duration_s'),payload.get('fps')
                if type(duration) in (int,float) and math.isfinite(duration) and type(fps) is int and duration>0 and fps>0:
                    frames=max(1,round(min(duration,36000/fps)*fps))
                objects=payload.get('objects',[]);objects=objects if isinstance(objects,list) else []
                required=sorted({o['model_id'] for o in objects if isinstance(o,dict) and o.get('required') is True and identity(o.get('model_id'))})
                detail=getattr(error,'detail',{})
                failure=dict(contract='bastion.run',schema_version=1,run_id='physical-'+uuid.uuid4().hex,scenario_id=sid,status='failed',
                    input_scenario_sha256=sha256(source) if source.is_file() else None,seed=seed,
                    expected_frame_count=frames,actual_frames_by_observer={},required_model_ids=required,loaded_model_ids=[],validation_passed=False,artifacts=[],
                    errors=[dict(code=detail.get('code','physical_replay_failed'),location=detail.get('location',str(source)),
                        cause=detail.get('cause',detail.get('message',str(error))),fix=detail.get('fix','Correct the indicated input and choose a new output folder.'))])
                validate(failure,'preflight-failure')
                output.mkdir(parents=True,exist_ok=True);write_json(output/'manifest.json',failure)
            except Exception as persistence_error:
                # Keep the original cause and disclose any separate failure to
                # persist evidence; never replace it with a false success.
                print(json.dumps(dict(stage='failed_manifest_unavailable',location=str(output),cause=str(persistence_error))),file=sys.stderr)
        raise


def _generate(scenario_path,observer_id,runtime,ffmpeg,output,timeout=900):
    scenario_path,output=Path(scenario_path).resolve(),Path(output).resolve()
    scenario=read(scenario_path)
    validate(scenario,scenario_path,scenario_path.parent,True)
    if not Path(runtime).is_file():raise ContractError('runtime','Shipping executable missing; package the runtime first.')
    if not Path(ffmpeg).is_file():raise ContractError('ffmpeg','Encoder missing; run Setup-VideoEncoder.ps1 first.')
    observers={item['observer_id']:item for item in scenario['observers']}
    selected=list(observers) if observer_id is None else ([observer_id] if isinstance(observer_id,str) else list(observer_id))
    if not selected or len(selected)!=len(set(selected)) or any(identity not in observers for identity in selected):
        raise ContractError('observer_id','Choose unique observers declared in scenario; omit selection to render all')
    for identity in selected:
        if observers[identity]['camera']['exposure_ev100']!=0:
            raise ContractError(f'observer/{identity}/camera/exposure_ev100','Current Shipping renderer uses a fixed display profile; only nominal EV100=0 is supported')
    records=propagate(scenario,scenario_path,VERSION)
    validate_sequence(records,scenario)
    if len(records)>300: raise ContractError('duration_s,fps','Current Shipping replay adapter limit is 300 frames per observer')
    output.mkdir(parents=True,exist_ok=False)
    required=sorted({item['model_id'] for item in scenario['objects'] if item['required']})
    manifest=dict(contract='bastion.run',schema_version=1,run_id='physical-'+uuid.uuid4().hex,scenario_id=scenario['scenario_id'],status='validating',
                  input_scenario_sha256=sha256(scenario_path),seed=scenario['seed'],expected_frame_count=len(records),
                  actual_frames_by_observer={identity:0 for identity in selected},required_model_ids=required,loaded_model_ids=[],validation_passed=False,artifacts=[],errors=[])
    write_json(output/'manifest.json',manifest)
    def artifact(path,kind,index=None,observer=None):
        manifest['artifacts'].append(dict(path=str(path.relative_to(output)).replace('\\','/'),sha256=sha256(path),kind=kind,observer_id=observer,frame_index=index))
    try:
        manifest['status']='simulating'
        worldstate=output/'worldstate.jsonl'
        worldstate.write_text(''.join(json.dumps(item,separators=(',',':'))+'\n' for item in records),encoding='utf-8')
        artifact(worldstate,'worldstate')
        shutil.copyfile(scenario_path,output/'input-scenario.json')
        models={}
        packages={}
        for reference in scenario['model_packages']:
            source=(scenario_path.parent/reference['manifest']).resolve()
            model=read(source)
            models[model['model_id']]=model
            folder=output/'packages'/model['model_id']
            folder.mkdir(parents=True)
            link_or_copy(source.parent/model['asset']['file'],folder/'model.glb')
            link_or_copy(source.parent/model['license']['notice_file'],folder/'LICENSE.txt')
            # Keep upstream notices, source geometry and conversion provenance with data.
            for ancillary in source.parent.iterdir():
                if ancillary.is_file() and ancillary.name not in ('model.json','package.json','model.glb','LICENSE.txt'):
                    link_or_copy(ancillary,folder/ancillary.name)
            local_model=copy.deepcopy(model)
            local_model['asset']['file']='model.glb'
            local_model['license']['notice_file']='LICENSE.txt'
            write_json(folder/'model.json',local_model)
            package=folder/'package.json'
            write_json(package,dict(schema_version=1,id=model['model_id'],asset='model.glb',mesh_index=model['asset']['mesh_index'],
                                    license=model['license']['spdx'],provenance=f"Physical manifest {source}; source hash {sha256(source)}; asset transform applied by physical adapter"))
            packages[model['model_id']]=str(package)
        local_scenario=copy.deepcopy(scenario)
        for reference in local_scenario['model_packages']:
            reference['manifest']=f"packages/{reference['model_id']}/model.json"
        write_json(output/'scenario.json',local_scenario)
        environment=Environment(local_scenario,scenario_path.parent,output)
        shutil.copyfile(ROOT/'docs/SOURCE_CREDITS.md',output/'SOURCE_CREDITS.md')
        view=ObserverRenderer(scenario,records,models,packages,environment,output)
        manifest['status']='rendering'
        write_json(output/'manifest.json',manifest)
        annotations=[]
        for identity in selected:
            print(json.dumps(dict(stage='rendering',observer_id=identity,frames=len(records))),flush=True)
            observations,artifacts=view.render(identity,runtime,ffmpeg,timeout,len(selected)==1)
            annotations.extend(observations)
            manifest['artifacts'].extend(artifacts)
            manifest['actual_frames_by_observer'][identity]=len(observations)
            write_json(output/'manifest.json',manifest)
            print(json.dumps(dict(stage='observer_completed',observer_id=identity,frames=len(observations))),flush=True)
        environment.save(output)
        manifest['status']='exporting'
        write_json(output/'manifest.json',manifest)
        annotations.sort(key=lambda item:(item['frame_index'],item['observer_id']))
        annotations_path=output/'annotations.jsonl'
        annotations_path.write_text(''.join(json.dumps(item)+'\n' for item in annotations),encoding='utf-8')
        artifact(annotations_path,'annotations')
        write_json(output/'synchronization.json',dict(schema_version=1,worldstate_file='worldstate.jsonl',worldstate_sha256=sha256(worldstate),
            observer_ids=selected,frame_count=len(records),fps=scenario['fps'],timestamp_rule='frame_index/fps',annotation_order='frame_index then observer_id',
            instance_ids=sorted(view.labels),observations_by_observer={identity:f'observations/{identity}/annotations.jsonl' for identity in selected},
            pointing_by_observer={identity:observers[identity]['camera']['pointing'] for identity in selected}))
        manifest.update(status='completed',loaded_model_ids=sorted({item['model_id'] for item in scenario['objects']}),validation_passed=True)
        validate(manifest,'manifest',output,True)
        return manifest
    except Exception as error:
        manifest['status']='failed'
        detail=getattr(error,'detail',{})
        manifest['errors'].append(dict(code=detail.get('code','physical_replay_failed'),location=detail.get('location',str(output)),
                                       cause=detail.get('cause',detail.get('message',str(error))),fix='Correct the indicated input/output issue; inspect nested renderer manifests.'))
        raise
    finally:
        write_json(output/'manifest.json',manifest)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ['scenario','runtime','ffmpeg','output']: parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--observer',action='append',help='Select an observer; repeat for multiple observers; omit to render all declared observers')
    parser.add_argument('--timeout',type=float,default=900,help='Shipping timeout in seconds per observer')
    args=parser.parse_args()
    try:
        result=generate(args.scenario,args.observer,args.runtime,args.ffmpeg,args.output,args.timeout)
        print(json.dumps(dict(status=result['status'],frames=result['expected_frame_count'],observers=result['actual_frames_by_observer'],output=str(args.output))))
    except Exception as error:
        detail=getattr(error,'detail',dict(code='physical_replay_failed',location=str(args.output),cause=str(error),fix='Inspect input and output manifests.'))
        print(json.dumps(detail),file=sys.stderr)
        sys.exit(2)
