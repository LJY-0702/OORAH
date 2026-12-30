"""Create explicitly synthetic contract fixtures, not validated dynamics output."""
import copy
import hashlib
import json
from pathlib import Path
import shutil

root=Path(__file__).resolve().parents[1]
examples=Path(__file__).parent/'examples'
examples.mkdir(exist_ok=True)
package=root/'model-packages/contract-cube'
package.mkdir(exist_ok=True)
shutil.copyfile(root/'model-packages/proof-cube/model.glb',package/'model.glb')
(package/'LICENSE.txt').write_text('Original BASTION geometric fixture dedicated to the public domain under CC0 1.0.\nhttps://creativecommons.org/publicdomain/zero/1.0/\n',encoding='utf-8')
def write(path,data): path.write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
provenance=lambda kind,source:dict(kind=kind,source=source)
model=dict(contract='bastion.model',schema_version=1,model_id='contract-cube',display_name='Original 2m contract cube',
    body_origin='center_of_mass',render_scope='opaque_static_pbr',
    asset=dict(file='model.glb',sha256=hashlib.sha256((package/'model.glb').read_bytes()).hexdigest(),mesh_index=0),
    body_from_asset=dict(translation_m=[0,0,0],quaternion_xyzw=[0,0,0,1]),dimensions_m=[2,2,2],mass_kg=1,
    inertia_kg_m2=[[2/3,0,0],[0,2/3,0],[0,0,2/3]],
    physical_provenance=dict(dimensions=provenance('derived','Original cube vertices; body axes declared by fixture author'),
        mass=provenance('synthetic_assumption','1 kg contract fixture, not measured'),inertia=provenance('estimated','Uniform cube, I=m*(a^2+b^2)/12; not measured')),
    license=dict(spdx='CC0-1.0',source='Original BASTION generated geometry',notice_file='LICENSE.txt',redistribution_allowed=True,dataset_use_allowed=True))
write(package/'model.json',model)
state=lambda position,velocity:dict(position_m=position,velocity_m_s=velocity,quaternion_body_to_world_xyzw=[0,0,0,1],angular_velocity_body_rad_s=[0,0,0])
target_state=state([7000000,0,0],[0,7500,0])
observer_state=state([6999900,0,0],[0,7499,0])
dynamics=dict(mode='two_body_torque_free',integrator='RK4',gravity_mu_m3_s2=398600441800000,physics_steps_per_frame=4,
              approximations=['point_mass_Earth_no_J2','GCRF_orientation_declared_no_EOP_corrections','contract_example_not_integrated'])
scenario=dict(contract='bastion.scenario',schema_version=1,scenario_id='contract-example',epoch_utc='2026-10-12T00:00:00Z',seed=7,
    duration_s=1/30,fps=30,world_frame='GCRF',model_packages=[dict(model_id='contract-cube',manifest='../../model-packages/contract-cube/model.json')],
    objects=[dict(instance_id=1001,model_id='contract-cube',required=True,initial_state=target_state)],
    observers=[dict(observer_id='observer-1',initial_state=observer_state,camera=dict(projection='pinhole',width=1024,height=1024,
       horizontal_fov_deg=60,exposure_ev100=0,body_from_camera=dict(translation_m=[0,0,0],quaternion_xyzw=[-0.5,0.5,-0.5,0.5]),pointing=dict(mode='inertial_fixed')))],dynamics=dynamics)
write(examples/'scenario.json',scenario)
producer=dict(name='M06-contract-fixture',version='1',evidence_kind='contract_fixture')
world=dict(contract='bastion.worldstate',schema_version=1,scenario_id=scenario['scenario_id'],epoch_utc=scenario['epoch_utc'],frame_index=0,
    timestamp_s=0,fps=30,world_frame='GCRF',dynamics=dynamics,producer=producer,objects=[dict(instance_id=1001,exists=True,state=target_state)],
    observers=[dict(observer_id='observer-1',state=observer_state)])
write(examples/'worldstate.json',world)
(examples/'worldstate.jsonl').write_text(json.dumps(world)+'\n',encoding='utf-8')
focal=1024/(2*__import__('math').tan(__import__('math').radians(60)/2))
camera=dict(width=1024,height=1024,K=[[focal,0,512],[0,focal,512],[0,0,1]],
    T_camera_from_world_m=[[0,-1,0,0],[0,0,-1,0],[1,0,0,-6999900],[0,0,0,1]],
    coordinate_frame='CV_X_right_Y_down_Z_forward',pixel_convention='top_left_edges_pixel_centers_half')
label=dict(instance_id=1001,exists=True,world_state=target_state,range_m=100,relative_position_world_m=[100,0,0],relative_velocity_world_m_s=[0,1,0],
    range_rate_m_s=0,visible_pixel_count=324,visible_bbox_xyxy=[503,503,521,521],visibility_reason='visible',mask_value=1)
observation=dict(contract='bastion.observation',schema_version=1,scenario_id=scenario['scenario_id'],epoch_utc=scenario['epoch_utc'],frame_index=0,timestamp_s=0,fps=30,observer_id='observer-1',
    inputs=dict(rgb_file='observer-1/rgb/000000.png',observer_navigation_state=observer_state,navigation_source='truth',camera=camera),
    truth=dict(world_frame='GCRF',relative_reference='observer_body_origin_center_of_mass',observer_world_state=observer_state,camera=camera,
               targets=[label],mask_file='observer-1/mask/000000.png',orbit_representation='state_vector_at_epoch_with_gravity_model',gravity_mu_m3_s2=dynamics['gravity_mu_m3_s2']),producer=producer)
write(examples/'observation-visible.json',observation)
hidden=copy.deepcopy(observation)
hidden['truth']['targets'][0].update(visible_pixel_count=0,visible_bbox_xyxy=None,visibility_reason='occluded')
write(examples/'observation-occluded.json',hidden)
run=dict(contract='bastion.run',schema_version=1,run_id='contract-run',scenario_id=scenario['scenario_id'],status='validating',
    input_scenario_sha256=hashlib.sha256((examples/'scenario.json').read_bytes()).hexdigest(),seed=7,expected_frame_count=1,
    actual_frames_by_observer={'observer-1':0},required_model_ids=['contract-cube'],loaded_model_ids=[],validation_passed=False,artifacts=[],errors=[])
write(examples/'run.json',run)
print('Created contract fixtures; no physics or rendered-observation claim.')
