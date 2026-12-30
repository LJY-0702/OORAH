"""Original known-plane occlusion and core-PBR diagnostic, no external assets."""
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from assets.glb import write,flat_material

def build(destination):
    destination.mkdir(parents=True,exist_ok=True)
    for name,half in [('receiver',3),('blocker',.5)]:
        folder=destination/name;folder.mkdir(exist_ok=True)
        write(folder/'model.glb',[dict(positions=[[-half,-half,0],[half,-half,0],[half,half,0],[-half,half,0]],
            normals=[[0,0,1]]*4,indices=[0,1,2,0,2,3],material=flat_material([.5,.5,.5]))])
        (folder/'package.json').write_text(json.dumps(dict(schema_version=1,id=f'p3-{name}',asset='model.glb',mesh_index=0,
            license='CC0-1.0',provenance='Original known geometry shadow diagnostic')),encoding='utf-8')
    for mode in ['none','shadowmap_sun','raytraced_sun']:
        scene=dict(schema_version=1,width=256,height=256,timestamp_s=0,
            camera=dict(position_m=[0,0,0],rotation_deg=[0,0,0],horizontal_fov_deg=60),light_rotation_deg=[0,45,0],
            objects=[dict(instance_id=i,package=str((destination/name/'package.json').resolve()),required=True,
                position_m=[x,0,0],rotation_deg=[0,0,0]) for i,name,x in [(1,'receiver',10),(2,'blocker',8)]],
            render_profile=dict(exposure_bias_ev=2,sun_intensity=5,atmosphere_enabled=False,target_shadow_mode=mode))
        (destination/f'{mode}.json').write_text(json.dumps(scene,indent=2),encoding='utf-8')
    for roughness in [0,1]:
        folder=destination/f'metal-roughness-{roughness}';folder.mkdir(exist_ok=True)
        material=flat_material([.5,.5,.5]);material['pbrMetallicRoughness'].update(metallicFactor=1,roughnessFactor=roughness)
        write(folder/'model.glb',[dict(positions=[[-3,-3,0],[3,-3,0],[3,3,0],[-3,3,0]],
            normals=[[0,0,1]]*4,indices=[0,1,2,0,2,3],material=material)])
        (folder/'package.json').write_text(json.dumps(dict(schema_version=1,id=f'p3-metal-{roughness}',asset='model.glb',mesh_index=0,
            license='CC0-1.0',provenance='Original core-PBR roughness diagnostic, not measured spacecraft BRDF')),encoding='utf-8')
        scene['objects']=scene['objects'][:1];scene['objects'][0]['package']=str((folder/'package.json').resolve())
        scene['render_profile'].update(target_shadow_mode='none',sun_intensity=5,exposure_bias_ev=2)
        scene['light_rotation_deg']=[0,0,0]
        (destination/f'material-{roughness}.json').write_text(json.dumps(scene,indent=2),encoding='utf-8')
    return destination

if __name__=='__main__':
    print(build(ROOT/'.cache/p3-shadow-fixture-repro'))
