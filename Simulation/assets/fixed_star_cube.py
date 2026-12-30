"""Bake authoritative star directions once into six inertially fixed PNG faces."""
import hashlib
import json
import math
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw
from assets.glb import write, flat_material

# Image axes are world directions; v increases down the image.
FACES=[('px',[1,0,0],[0,1,0],[0,0,-1]),('nx',[-1,0,0],[0,-1,0],[0,0,-1]),
       ('py',[0,1,0],[-1,0,0],[0,0,-1]),('ny',[0,-1,0],[1,0,0],[0,0,-1]),
       ('pz',[0,0,1],[0,1,0],[1,0,0]),('nz',[0,0,-1],[0,1,0],[-1,0,0])]


def write_fixed_star_cube(folder,apparent,catalogue,angular_radius_rad,gain=1,size=4096,radius_m=5e10):
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=False)
    if len(apparent['stars'])!=len(catalogue):raise ValueError('Catalogue size mismatch')
    if any(a['hip']!=b['hip'] for a,b in zip(apparent['stars'],catalogue)):raise ValueError('Catalogue identity mismatch')
    directions=np.asarray([s['apparent_direction_gcrs'] for s in apparent['stars']])
    primitives=[];faces=[]
    for name,n,u,v in FACES:
        image=Image.new('RGB',(size,size));draw=ImageDraw.Draw(image)
        z=directions@np.asarray(n);indices=np.flatnonzero(z>0)
        for i in indices:
            # Reject spots outside this face before perspective division.
            # Near the face's camera plane, the loose circular projection
            # otherwise explodes and incorrectly paints the entire image.
            margin=2*math.sin(angular_radius_rad)
            if abs(float(directions[i]@u))>z[i]+margin or abs(float(directions[i]@v))>z[i]+margin:continue
            a=float(directions[i]@u/z[i]);b=float(directions[i]@v/z[i])
            # Perspective stretches a spherical spot toward face edges.
            r=size/2*math.tan(angular_radius_rad)*math.sqrt(1+a*a+b*b)/z[i]
            x=(a+1)*size/2;y=(b+1)*size/2
            if x+r<0 or y+r<0 or x-r>=size or y-r>=size:continue
            linear=min(1,gain*10**(-.4*(catalogue[i]['vmag']+1.44)))
            # Runtime base-colour PNGs are sRGB textures. Preserve the former
            # linear vertex/material intensity through their sRGB decode.
            encoded=12.92*linear if linear<=.0031308 else 1.055*linear**(1/2.4)-.055
            value=round(255*encoded)
            draw.ellipse((x-r,y-r,x+r,y+r),fill=(value,)*3)
        path=folder/f'{name}.png';image.save(path)
        points=[(0,0),(1,0),(1,1),(0,1)]
        positions=[(radius_m*(np.asarray(n)+(2*x-1)*np.asarray(u)+(2*y-1)*np.asarray(v))).tolist() for x,y in points]
        material=flat_material([1,1,1],True)
        material['image']=dict(bytes=path.read_bytes(),mime='image/png')
        primitives.append(dict(positions=positions,normals=[[-c for c in n]]*4,uv=points,indices=[0,1,2,0,2,3],material=material))
        faces.append(dict(name=name,file=path.name,normal=n,image_u=u,image_v=v,sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    write(folder/'model.glb',primitives)
    manifest=dict(schema_version=1,id='hipparcos-fixed-image-cube',asset='model.glb',mesh_index=0,
        asset_sha256=hashlib.sha256((folder/'model.glb').read_bytes()).hexdigest(),license='CC-BY-NC-3.0-IGO',
        provenance='Fixed image bake of ESA Hipparcos catalogue directions at the reference capture',
        body_from_asset=dict(translation_m=[0,0,0],quaternion_xyzw=[0,0,0,1]))
    (folder/'package.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    (folder/'LICENSE.txt').write_text('ESA 1997 SP-1200 Hipparcos; CC BY-NC 3.0 IGO. Credit: ESA.\nhttps://creativecommons.org/licenses/by-nc/3.0/igo/\nBASTION generated PNG cube faces; fixed star directions, schematic brightness.\n',encoding='utf-8')
    (folder/'fixed-background.json').write_text(json.dumps(dict(faces=faces,face_size=size,reference_timestamp_utc=apparent['timestamp_utc'],
        fixed_world_axes=True,camera_translation_ignored=True,star_count=len(catalogue),gain=gain,
        brightness_encoding='sRGB PNG encoded from schematic linear intensity',
        approximation='Fixed reference-capture apparent directions; no subsequent stellar motion, parallax or aberration',requires_language_model=False),indent=2)+'\n',encoding='utf-8')
    return manifest
