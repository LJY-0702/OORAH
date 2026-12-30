"""Prepare traceable NASA/Kenney targets, WGS84 Earth and HYG star background."""
import copy
import csv
import hashlib
import io
import json
import math
import posixpath
from pathlib import Path
import shutil
import struct
import sys
import zipfile

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from assets.glb import write,load,flat_material
from adapter.geometry import vector,rotation,cross,normalized

CACHE=ROOT/'.setup-cache/environment-assets'
WGS_A=6378137.0;WGS_INV_F=298.257223563;WGS_B=WGS_A*(1-1/WGS_INV_F)
LOCK={item['name']:item for item in json.loads((ROOT/'dependencies/environment-assets.lock.json').read_text(encoding='utf-8-sig'))}


def dump(path,value):path.write_text(json.dumps(value,indent=2)+'\n',encoding='utf-8')


def package(folder,primitives,notice,source,properties=None):
    folder.mkdir(parents=True,exist_ok=True)
    write(folder/'model.glb',primitives)
    (folder/'LICENSE.txt').write_text(notice+'\n',encoding='utf-8')
    provenance=dict(source=source,converter='Simulation/assets/build_packages.py',source_sha256={name:item['sha256'] for name,item in LOCK.items() if name in source.get('files',[])},properties=properties or {})
    dump(folder/'provenance.json',provenance)
    return hashlib.sha256((folder/'model.glb').read_bytes()).hexdigest()


def target(identifier,primitives,length,mass,notice,source,length_reference=None):
    all_vertices=[p for primitive in primitives for p in primitive['positions']]
    lo=[min(p[i] for p in all_vertices) for i in range(3)];hi=[max(p[i] for p in all_vertices) for i in range(3)]
    center=[(lo[i]+hi[i])/2 for i in range(3)]
    reference=all_vertices if length_reference is None else length_reference
    span=max(max(p[i] for p in reference)-min(p[i] for p in reference) for i in range(3))
    scale=length/span
    for primitive in primitives:primitive['positions']=[[(p[i]-center[i])*scale for i in range(3)] for p in primitive['positions']]
    q=[.5,-.5,-.5,.5] # standard glTF right/up/back → canonical forward/left/up
    physical=[vector(rotation(q),p) for primitive in primitives for p in primitive['positions']]
    dimensions=[max(p[i] for p in physical)-min(p[i] for p in physical) for i in range(3)]
    inertia=[mass*(sum(d*d for j,d in enumerate(dimensions) if j!=i))/12 for i in range(3)]
    folder=ROOT/'model-packages'/identifier
    sha=package(folder,primitives,notice,source,dict(scale_factor=scale,geometry_center_source_units=center,dimensions_m=dimensions,
                com='AABB geometric center assumed COM',inertia='uniform bounding box estimate',materials='opaque; source node transforms baked; NASA textures omitted; unsupported material extensions omitted'))
    license_id='CC0-1.0' if identifier=='kenney-banana' else 'NASA-1.3'
    model=dict(contract='bastion.model',schema_version=1,model_id=identifier,display_name=source['display_name'],body_origin='center_of_mass',render_scope='opaque_static_pbr',
               asset=dict(file='model.glb',sha256=sha,mesh_index=0),body_from_asset=dict(translation_m=[0,0,0],quaternion_xyzw=q),
               dimensions_m=dimensions,mass_kg=mass,inertia_kg_m2=[[inertia[i] if i==j else 0 for j in range(3)] for i in range(3)],
               physical_provenance=dict(dimensions=dict(kind='estimated',source=source['scale_notice']),mass=dict(kind='synthetic_assumption',source=source['mass_notice']),
                                        inertia=dict(kind='estimated',source='Uniform bounding box about assumed geometric-center COM; no measured inertia')),
               license=dict(spdx=license_id,source=source['url'],notice_file='LICENSE.txt',redistribution_allowed=True,dataset_use_allowed=True))
    dump(folder/'model.json',model)
    dump(folder/'package.json',dict(schema_version=1,id=identifier,asset='model.glb',mesh_index=0,license=license_id,provenance=source['url']))
    if identifier!='kenney-banana':
        shutil.copyfile(CACHE/'nasa-meta.json',folder/'NASA-repository-meta.json')
        shutil.copyfile(CACHE/'NASA-1.3.txt',folder/'NASA-1.3.txt')
    return model


def models():
    nasa_notice='NASA 3D Resources. Landsat 7 geometry by NASA/Christopher M. Garcia; Bennu geometry by NASA/Michael C. Nolan.\nRepository revision 11ebb4ee043715aefbba6aeec8a61746fad67fa7. NASA repository metadata identifies NASA Open Source Agreement 1.3; full license and metadata retained.\nNASA media guidelines: https://www.nasa.gov/nasa-brand-center/images-and-media/ . NASA polygon/media used with source attribution, no NASA endorsement.\nBASTION modifications: default node transforms baked, geometric-center recentering, declared uniform scaling, flat normals, two-sided faces baked to front/back geometry, opaque material approximation. NASA texture maps are omitted to avoid logos. Synthetic render output is by BASTION, not NASA.\nSource GLB/STL URLs and hashes are preserved in provenance.json. Original source is provided alongside transformed geometry; all BASTION conversion code is original.'
    satellite=load((CACHE/'landsat7.glb').read_bytes())
    body=[p for primitive in satellite if primitive['source_mesh_name'] in ('body','body2') for p in primitive['positions']]
    sat=target('nasa-landsat7',satellite,4.3,2200,nasa_notice,dict(files=['landsat7.glb'],display_name='NASA Landsat 7 geometry; nominal-scale approximation',
               url=LOCK['landsat7.glb']['url'],scale_notice='Fit longest body/body2 AABB dimension to USGS nominal 4.3 m; identifying this span with published length is an assumption. Deployed outer span is not measured.',
               mass_notice='USGS approximate 2200 kg chosen as nominal mass; no fuel/current-mass measurement'),body)
    shutil.copyfile(CACHE/'landsat7.glb',ROOT/'model-packages/nasa-landsat7/source-original.glb')
    blob=(CACHE/'bennu.stl').read_bytes();count=struct.unpack_from('<I',blob,80)[0]
    if len(blob)!=84+count*50:raise ValueError('Expected binary triangle STL')
    positions=[];normals=[]
    for index in range(count):
        values=struct.unpack_from('<12fH',blob,84+index*50);n=list(values[:3]);length=math.hypot(*n)
        for v in range(3):positions.append(list(values[3+v*3:6+v*3]));normals.append([x/length for x in n] if length else [0,0,1])
    asteroid=target('nasa-bennu-shaped',[dict(positions=positions,normals=normals,indices=list(range(len(positions))),material=flat_material([.28,.25,.22]))],2.5,5000,nasa_notice,
                   dict(files=['bennu.stl'],display_name='Synthetic metre-scale Bennu-shaped object',url=LOCK['bennu.stl']['url'],scale_notice='Original NASA Bennu shape uniformly resized to 2.5 m longest span; not actual Bennu size or a measured meteorite',mass_notice='5000 kg synthetic mass assumption; not Bennu measured mass'))
    shutil.copyfile(CACHE/'bennu.stl',ROOT/'model-packages/nasa-bennu-shaped/source-original.stl')
    with zipfile.ZipFile(CACHE/'kenney-food-kit.zip') as archive:
        banana=load(archive.read('Models/GLB format/banana.glb'),True,lambda uri:archive.read(posixpath.normpath(posixpath.join('Models/GLB format',uri))))
        license_text=archive.read('License.txt').decode('utf-8-sig').replace('\r\n','\n')
    ban=target('kenney-banana',banana,.25,.12,'Kenney Food Kit 2.0, banana. CC0-1.0.\nSource: https://kenney.nl/assets/food-kit\nArchive member Models/GLB format/banana.glb. BASTION baked transforms, centered geometry, scaled longest span to 0.25 m; preserves embedded CC0 texture. Stylized geometry, assumed COM/mass/inertia.\n\n'+license_text,
               dict(files=['kenney-food-kit.zip'],display_name='Kenney stylized banana',url=LOCK['kenney-food-kit.zip']['url'],scale_notice='Stylized banana scaled to assumed 0.25 m longest dimension, not a scan or measurement',mass_notice='0.12 kg synthetic banana mass assumption'))
    return [sat,asteroid,ban]


def earth():
    longitude_segments=512;latitude_segments=256;e2=1-(WGS_B/WGS_A)**2
    positions=[];normals=[];uv=[];indices=[]
    for y in range(latitude_segments+1):
        latitude=math.pi/2-y*math.pi/latitude_segments;cl,sl=math.cos(latitude),math.sin(latitude)
        radius=WGS_A/math.sqrt(1-e2*sl*sl)
        for x in range(longitude_segments+1):
            longitude=-math.pi+x*2*math.pi/longitude_segments;c,s=math.cos(longitude),math.sin(longitude)
            positions.append([radius*cl*c,radius*cl*s,radius*(1-e2)*sl]);normals.append([cl*c,cl*s,sl]);uv.append([x/longitude_segments,y/latitude_segments])
    row=longitude_segments+1
    for y in range(latitude_segments):
        for x in range(longitude_segments):
            a=y*row+x;b=a+1;c=a+row;d=c+1
            if y>0:indices.extend([a,c,b])
            if y<latitude_segments-1:indices.extend([b,c,d])
    material=flat_material([1,1,1],True);material['image']=dict(bytes=(CACHE/'earth.jpg').read_bytes(),mime='image/jpeg')
    folder=ROOT/'environment-packages/wgs84-earth'
    notice='NASA Goddard Blue Marble 2002: Reto Stoeckli, Robert Simmon; MODIS groups, USGS EROS/Flagstaff. https://visibleearth.nasa.gov/images/57723/the-blue-marble\nNASA media guidelines: https://www.nasa.gov/nasa-brand-center/images-and-media/ ; no endorsement. Historical mosaic, not current weather.\nOriginal BASTION geodetic ellipsoid tessellation and UV mapping; NGA WGS84 a=6378137 m, 1/f=298.257223563. Texture embedded unchanged; physical-scale geometry. Unlit display approximation, no day/night illumination or atmosphere.\nNGA.STND.0036_1.0.0 2014-07-08 defining parameters: https://earth-info.nga.mil/?action=wgs84&dir=wgs84'
    sha=package(folder,[dict(positions=positions,normals=normals,uv=uv,indices=indices,material=material)],notice,dict(files=['earth.jpg'],url=LOCK['earth.jpg']['url']),
                dict(a_m=WGS_A,b_m=WGS_B,inverse_flattening=WGS_INV_F,longitude_segments=longitude_segments,latitude_segments=latitude_segments,
                     appearance='Unlit historical mosaic for geometric demonstration; no day/night, solar radiometry or atmosphere',
                     tessellation_chord_error_bound_m=2*WGS_A*(1-math.cos(math.pi/latitude_segments/2)),
                     tessellation_bound_note='Conservative sum of latitude and longitude chord errors; excludes float storage error'))
    dump(folder/'package.json',dict(schema_version=1,id='wgs84-earth',asset='model.glb',asset_sha256=sha,mesh_index=0,license='LicenseRef-NASA-Media',provenance='NGA WGS84 ellipsoid; NASA Blue Marble',body_from_asset=dict(translation_m=[0,0,0],quaternion_xyzw=[0,0,0,1])))


def stars():
    rows=[]
    with (CACHE/'hyg-v41.csv').open(encoding='utf-8-sig',newline='') as stream:
        for row in csv.DictReader(stream):
            if row['id']=='0' or not row['mag'] or float(row['mag'])>6:continue
            rows.append({key:row[key] for key in ['id','hip','hd','hr','proper','ra','dec','mag']})
    positions=[];normals=[];colors=[];indices=[];radius=1e8
    for row in rows:
        ra=float(row['ra'])*math.pi/12;dec=math.radians(float(row['dec']));magnitude=float(row['mag'])
        direction=[math.cos(dec)*math.cos(ra),math.cos(dec)*math.sin(ra),math.sin(dec)]
        right=normalized(cross(direction,[0,0,1] if abs(direction[2])<.99 else [0,1,0]));up=cross(right,direction)
        size=radius*(.001+.0015*max(0,min(1,(6-magnitude)/7.5)))
        brightness=.15+.85*10**(-.4*(magnitude+1.44));brightness=max(.15,min(1,brightness))
        base=len(positions)
        for x,y in [(-1,-1),(1,-1),(1,1),(-1,1)]:
            positions.append([radius*direction[i]+size*(x*right[i]+y*up[i]) for i in range(3)]);normals.append([-v for v in direction]);colors.append([brightness,brightness,brightness,1])
        # right × up = -direction, facing the interior of the sky shell.
        indices.extend([base,base+1,base+2,base,base+2,base+3])
    folder=ROOT/'environment-packages/hyg-starfield'
    notice='HYG Database v4.1 by David Nash / astronexus; combines Hipparcos, Yale Bright Star and Gliese catalogues.\nCC BY-SA 4.0 https://creativecommons.org/licenses/by-sa/4.0/\nRevision c7f7f883fe678cc7680169a50ccd7dcc49b060ce. BASTION subset: apparent visual mag <=6, excludes Sun; static epoch/equinox 2000 directions. No proper motion, parallax, aberration or photometric calibration.\nOriginal BASTION quad representation/approximate brightness. This derived catalogue, star geometry and demo RGB/video are distributed under CC BY-SA 4.0 with modifications identified.\n\n'+(CACHE/'hyg-LICENSE.txt').read_text(encoding='utf-8')
    sha=package(folder,[dict(positions=positions,normals=normals,colors=colors,indices=indices,material=flat_material([1,1,1],True))],notice,dict(files=['hyg-v41.csv'],url=LOCK['hyg-v41.csv']['url']),dict(star_count=len(rows),epoch_equinox='2000.0',ra_units='hours',dec_units='degrees',render_shell_radius_m=radius,brightness='schematic monotonic apparent magnitude; finite angular quads, no sensor PSF'))
    dump(folder/'catalogue.json',rows)
    dump(folder/'package.json',dict(schema_version=1,id='hyg-starfield',asset='model.glb',asset_sha256=sha,mesh_index=0,license='CC-BY-SA-4.0',provenance='David Nash HYG v4.1 bright-star subset',body_from_asset=dict(translation_m=[0,0,0],quaternion_xyzw=[0,0,0,1])))


if __name__=='__main__':
    for name,item in LOCK.items():
        if hashlib.sha256((CACHE/name).read_bytes()).hexdigest()!=item['sha256']:raise ValueError(f'Source hash mismatch: {name}')
    result=models();earth();stars()
    print(json.dumps(dict(models=[dict(id=item['model_id'],dimensions_m=item['dimensions_m']) for item in result],earth_a_m=WGS_A,earth_b_m=WGS_B)))
