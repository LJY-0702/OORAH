"""NASA historical cloud-inclusive Earth and physical-radius untextured Moon."""
import hashlib
import json
import math
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from assets.glb import load,write,flat_material


def manifest(folder,identifier,credit):
    value=dict(schema_version=1,id=identifier,asset='model.glb',
        asset_sha256=hashlib.sha256((folder/'model.glb').read_bytes()).hexdigest(),mesh_index=0,
        license='LicenseRef-NASA-Media',provenance=credit,
        body_from_asset=dict(translation_m=[0,0,0],quaternion_xyzw=[0,0,0,1]))
    (folder/'package.json').write_text(json.dumps(value,indent=2)+'\n',encoding='utf-8')


def main():
    cache=ROOT/'.setup-cache/environment-assets'
    image=cache/'earth-viirs-2015.jpg'
    if hashlib.sha256(image.read_bytes()).hexdigest()!='edce5621bfa6789ab9c4b21a1eb081b25cbdd1c68d2005d653717fb8bfa7d5a0':raise ValueError('NASA derived JPEG hash mismatch')
    earth=ROOT/'environment-packages/wgs84-viirs-earth';earth.mkdir(exist_ok=True)
    # Keep source UVs when replacing its image; load() otherwise intentionally
    # drops texture coordinates for flat-colour target conversions.
    primitives=load((ROOT/'environment-packages/wgs84-earth/model.glb').read_bytes(),preserve_textures=True)
    for p in primitives:
        p['material']=flat_material([1,1,1]);p['material']['pbrMetallicRoughness']['roughnessFactor']=1
        p['material']['image']=dict(bytes=image.read_bytes(),mime='image/jpeg')
    write(earth/'model.glb',primitives)
    manifest(earth,'wgs84-viirs-earth','NGA WGS84; NASA GSFC VIIRS October 14 2015 historical cloud-inclusive mosaic')
    notice='NASA GSFC, Blue Marble Next Generation with VIIRS cloud cover, October 14 2015.\nCredit: Jesse Allen (visualizer, SSAI); Amy Moran (animator, Global Science and Technology, Inc.).\nhttps://svs.gsfc.nasa.gov/30763/\nOriginal 10800 x 5400 TIFF: https://svs.gsfc.nasa.gov/vis/a030000/a030700/a030763/global_vir_2015287_mosaic_sm.tif\nOriginal SHA256: e51ba5bad47be7e3f91e26e4e61fd3db6b0be87ab96619e34f6d65776dd7ca92\nBASTION conversion: FFmpeg 6ae491a26c, JPEG q=2, original dimensions. Lossy format conversion; no generated imagery, recolouring or fabricated clouds.\nOriginal BASTION WGS84 geodetic mesh, a=6378137 m, 1/f=298.257223563. Opaque rough lit surface.\nClouds are baked historical appearance; no cloud height/weather truth. Pacific seam, multi-orbit cloud motion and sunglint artifacts are in the source.\nNASA media notice: https://www.nasa.gov/nasa-brand-center/images-and-media/ . No NASA endorsement.\n'
    (earth/'LICENSE.txt').write_text(notice,encoding='utf-8')
    (earth/'provenance.json').write_text(json.dumps(dict(source_supported=dict(source_url='https://svs.gsfc.nasa.gov/30763/',
        original_sha256='e51ba5bad47be7e3f91e26e4e61fd3db6b0be87ab96619e34f6d65776dd7ca92',derived_jpeg_sha256=hashlib.sha256(image.read_bytes()).hexdigest()),
        inference=dict(appearance='historical opaque cloud-inclusive mosaic; approximate PBR display'),
        project_validated=dict(dimensions_px=[10800,5400],geometry='unchanged original WGS84 template')),indent=2)+'\n',encoding='utf-8')
    moon=ROOT/'environment-packages/physical-moon';moon.mkdir(exist_ok=True)
    positions=[];normals=[];indices=[];nlat=64;nlon=128;radius=1737400
    for y in range(nlat+1):
        latitude=math.pi/2-math.pi*y/nlat
        for x in range(nlon+1):
            longitude=math.tau*x/nlon
            n=[math.cos(latitude)*math.cos(longitude),math.cos(latitude)*math.sin(longitude),math.sin(latitude)]
            normals.append(n);positions.append([radius*v for v in n])
    for y in range(nlat):
        for x in range(nlon):
            a=y*(nlon+1)+x;b=a+1;c=a+nlon+1;d=c+1
            if y>0:indices.extend([a,c,b])
            if y<nlat-1:indices.extend([b,c,d])
    write(moon/'model.glb',[dict(positions=positions,normals=normals,indices=indices,material=flat_material([.12]*3))])
    manifest(moon,'physical-moon','Original BASTION untextured sphere; NASA Moon Fact Sheet radius reference')
    (moon/'LICENSE.txt').write_text('Original BASTION sphere geometry; NASA Moon Fact Sheet reference values.\nhttps://nssdc.gsfc.nasa.gov/planetary/factsheet/moonfact.html\nMean radius 1737.4 km; mean geometric albedo 0.12 is a nominal material display choice, not a calibrated BRDF.\nJPL DE440s supplies geocentric position; no lunar terrain, texture, libration or ROLO implementation is included.\nNo NASA endorsement.\n',encoding='utf-8')
    print(json.dumps(dict(earth_glb_bytes=(earth/'model.glb').stat().st_size,moon_radius_m=radius)))


if __name__=='__main__':main()
