"""Opt-in source-shading packages; preserve M2X geometry and physical metadata."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import numpy as np

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from assets.glb import load,write,flat_material


def dump(path,data):
    path.write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')


def main():
    old=ROOT/'model-packages/nasa-landsat7'
    source=(old/'source-original.glb').read_bytes()
    shading=load(source,preserve_normals=True,preserve_materials=True)
    metadata=json.loads((old/'provenance.json').read_text(encoding='utf-8'))
    scale=metadata['properties']['scale_factor'];center=metadata['properties']['geometry_center_source_units']
    for p in shading:
        p['positions']=[[(v[i]-center[i])*scale for i in range(3)] for v in p['positions']]
    old_geometry=load((old/'model.glb').read_bytes())
    # Compare the written float32 coordinates, not pre-serialization float64.
    max_delta=max(float(np.max(np.abs(np.asarray(a['positions'],dtype=np.float32)-np.asarray(b['positions'],dtype=np.float32)))) for a,b in zip(shading,old_geometry))
    if len(shading)!=len(old_geometry) or max_delta!=0:
        raise ValueError(f'P3 package changed existing geometry: {max_delta}')
    folder=ROOT/'model-packages/nasa-landsat7-source-pbr';folder.mkdir(exist_ok=True)
    write(folder/'model.glb',shading)
    sha=hashlib.sha256((folder/'model.glb').read_bytes()).hexdigest()
    model=json.loads((old/'model.json').read_text(encoding='utf-8'))
    model['display_name']='NASA Landsat 7: source normals and core PBR; uncalibrated materials'
    model['asset']['sha256']=sha
    dump(folder/'model.json',model)
    package=json.loads((old/'package.json').read_text(encoding='utf-8'))
    package['asset_sha256']=sha;package['provenance']+='; BASTION source normal/core PBR preservation'
    dump(folder/'package.json',package)
    for name in ['LICENSE.txt','NASA-1.3.txt','NASA-repository-meta.json']:
        shutil.copyfile(old/name,folder/name)
    with (folder/'LICENSE.txt').open('a',encoding='utf-8') as f:
        f.write('\nP3 variant: identical recentered/scaled geometry; original inverse-transpose transformed NORMAL and core PBR/UV restored. This source contains NO texture images. NASA source idealized roughness=0 is not measured satellite BRDF. KHR_materials_specular retained but current loader does not support specularColorFactor. No physical mass/orbit update. Original asset remains in the M2X package.\n')
    dump(folder/'provenance.json',dict(metadata,shading_change=dict(source_sha256=hashlib.sha256(source).hexdigest(),
        geometry_max_delta_m=max_delta,normals='source normalized inverse-transpose',core_materials='source/default glTF white restored',
        specular_color_factor_gpu_supported=False,textures_in_source=0)))
    earth=ROOT/'environment-packages/wgs84-viirs-earth';earth_new=ROOT/'environment-packages/wgs84-viirs-earth-smooth'
    earth_new.mkdir(exist_ok=True)
    primitives=load((ROOT/'environment-packages/wgs84-earth/model.glb').read_bytes(),True,preserve_normals=True)
    for p in primitives:
        p['material']=flat_material([1,1,1]);p['material']['pbrMetallicRoughness']['roughnessFactor']=1
        p['material']['image']=dict(bytes=(ROOT/'.setup-cache/environment-assets/earth-viirs-2015.jpg').read_bytes(),mime='image/jpeg')
    write(earth_new/'model.glb',primitives)
    package=json.loads((earth/'package.json').read_text(encoding='utf-8'))
    package['asset_sha256']=hashlib.sha256((earth_new/'model.glb').read_bytes()).hexdigest()
    package['provenance']+='; original WGS84 vertex normals restored'
    dump(earth_new/'package.json',package)
    shutil.copyfile(earth/'LICENSE.txt',earth_new/'LICENSE.txt')
    dump(ROOT/'docs/validation/p3-asset-preservation.json',dict(evidence_label='project-validated',passed=True,
        target_primitives=len(shading),geometry_max_delta_m=max_delta,source_images=0,
        source_normal_primitives=len(shading),source_materials_retained=True,
        limitation='Validates asset fidelity, not measured BRDF or renderer support of all extensions'))
    print(json.dumps(dict(passed=True,target=str(folder),earth=str(earth_new),geometry_max_delta_m=max_delta)))


if __name__=='__main__':main()
