"""One observer's camera replay and physical labels from shared, immutable truth."""
import copy
import json
import math

from adapter.geometry import camera_pose,object_pose
from adapter.visibility import explain_visibility
from contracts.validate import ContractError,validate
from replay.sequence import replay,sha256,write_json


class ObserverRenderer:
    def __init__(self,scenario,records,models,packages,environment,output):
        if len(scenario['objects'])>30000:
            raise ContractError('observer/local_labels','Render scope exceeds 30000 labels; never truncate the world')
        self.scenario=scenario
        self.records=records
        self.models=models
        self.packages=packages
        self.environment=environment
        self.output=output
        self.labels={item['instance_id']:index+1 for index,item in enumerate(scenario['objects'])}
        self.model_by_instance={item['instance_id']:models[item['model_id']] for item in scenario['objects']}

    def render(self,observer_id,runtime,ffmpeg,timeout,single_observer=False):
        definition=next(item for item in self.scenario['observers'] if item['observer_id']==observer_id)
        samples,cameras=[],[]
        scene=None
        for record in self.records:
            states={item['instance_id']:item['state'] for item in record['objects']}
            observer=next(item['state'] for item in record['observers'] if item['observer_id']==observer_id)
            local_camera,camera=camera_pose(observer,definition['camera'],definition['initial_state'],states)
            background=self.environment.frame(record,observer['position_m'],observer_id,observer,camera)
            cameras.append(camera)
            objects=[dict(instance_id=self.labels[item['instance_id']],**object_pose(states[item['instance_id']],self.models[item['model_id']],observer['position_m'])) for item in self.scenario['objects']]
            if scene is None:
                scene=dict(schema_version=1,width=camera['width'],height=camera['height'],timestamp_s=0,camera=local_camera,
                           objects=[dict(**pose,package=self.packages[item['model_id']],required=item['required']) for item,pose in zip(self.scenario['objects'],objects)],**background)
            samples.append(dict(schema_version=1,frame_index=record['frame_index'],timestamp_s=record['timestamp_s'],camera=local_camera,objects=objects,**background))
        # Keep the original single-view input paths; multiple views have separate inputs.
        inputs=self.output/'inputs' if single_observer else self.output/'inputs'/observer_id
        inputs.mkdir(parents=True,exist_ok=True)
        write_json(inputs/'scene.json',scene)
        (inputs/'samples.jsonl').write_text(''.join(json.dumps(item)+'\n' for item in samples),encoding='utf-8')
        write_json(inputs/'id-map.json',{str(label):identity for identity,label in self.labels.items()})
        rendered=self.output/'rendered'/observer_id
        result=replay(inputs/'scene.json',inputs/'samples.jsonl',runtime,rendered,timeout,ffmpeg,self.scenario['fps'])
        local=[json.loads(line) for line in (rendered/'annotations.jsonl').read_text(encoding='utf-8').splitlines()]
        if len(local)!=len(self.records) or len(result['frames'])!=len(self.records):
            raise ContractError('observer/'+observer_id,'Rendered frame/annotation count differs from shared WorldState')
        annotations,artifacts=[],[]
        def artifact(path,kind,index=None):
            artifacts.append(dict(path=str(path.relative_to(self.output)).replace('\\','/'),sha256=sha256(path),kind=kind,observer_id=observer_id,frame_index=index))
        for record,frame,visible,camera in zip(self.records,result['frames'],local,cameras):
            annotation=self.annotation(record,frame,visible,camera,observer_id)
            annotations.append(annotation)
            rgb=rendered/frame['rgb'];mask=rendered/frame['instance_mask']
            artifact(rgb,'rgb',record['frame_index']);artifact(mask,'mask',record['frame_index'])
        folder=self.output/'observations'/observer_id;folder.mkdir(parents=True)
        path=folder/'annotations.jsonl'
        path.write_text(''.join(json.dumps(item)+'\n' for item in annotations),encoding='utf-8')
        artifact(path,'annotations');artifact(rendered/result['video']['file'],'mp4')
        return annotations,artifacts

    def annotation(self,record,frame,visible,camera,observer_id,producer_version='0.4.0'):
        rendered=self.output/"rendered"/observer_id
        observed={item['instance_id']:item for item in visible['objects']}
        observer=next(item['state'] for item in record['observers'] if item['observer_id']==observer_id)
        targets=[]
        for target in record['objects']:
            image=observed[self.labels[target['instance_id']]]
            if not image['loaded']:
                raise ContractError(f"observer/{observer_id}/frame/{record['frame_index']}/object/{target['instance_id']}",'A physical target package did not load')
            state=target['state']
            dp=[a-b for a,b in zip(state['position_m'],observer['position_m'])]
            dv=[a-b for a,b in zip(state['velocity_m_s'],observer['velocity_m_s'])]
            distance=math.hypot(*dp)
            reason,basis=explain_visibility(image['visible_pixel_count'],state,self.model_by_instance[target['instance_id']],camera)
            targets.append(dict(instance_id=target['instance_id'],exists=True,world_state=copy.deepcopy(state),range_m=distance,
                                relative_position_world_m=dp,relative_velocity_world_m_s=dv,range_rate_m_s=sum(a*b for a,b in zip(dp,dv))/distance,
                                visible_pixel_count=image['visible_pixel_count'],visible_bbox_xyxy=image['visible_bbox_xyxy'],
                                visibility_reason=reason,visibility_reason_basis=basis,mask_value=self.labels[target['instance_id']]))
        rgb=rendered/frame['rgb'];mask=rendered/frame['instance_mask']
        annotation=dict(contract='bastion.observation',schema_version=1,scenario_id=self.scenario['scenario_id'],epoch_utc=self.scenario['epoch_utc'],
                        frame_index=record['frame_index'],timestamp_s=record['timestamp_s'],fps=self.scenario['fps'],observer_id=observer_id,
                        inputs=dict(rgb_file=str(rgb.relative_to(self.output)).replace('\\','/'),observer_navigation_state=copy.deepcopy(observer),navigation_source='truth',camera=copy.deepcopy(camera)),
                        truth=dict(world_frame='GCRF',relative_reference='observer_body_origin_center_of_mass',targets=targets,
                                   mask_file=str(mask.relative_to(self.output)).replace('\\','/'),observer_world_state=copy.deepcopy(observer),camera=camera,
                                   orbit_representation='state_vector_at_epoch_with_gravity_model',gravity_mu_m3_s2=self.scenario['dynamics']['gravity_mu_m3_s2']),
                        producer=dict(name='bastion-physical-render-adapter',version=producer_version,evidence_kind='simulated'))
        validate(annotation,f"observation/{observer_id}/frame={record['frame_index']}")
        return annotation
