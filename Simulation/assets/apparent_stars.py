"""Direction-preserving circular stellar spots; approximate sensor appearance.

Centres come exclusively from adapter.astronomy, never random sky positions.
Spot radius/gain are display parameters, not an astrometric correction.
"""
import hashlib
import json
import math
from pathlib import Path
from adapter.geometry import cross, normalized
from assets.glb import write, flat_material


def write_star_package(folder, apparent, catalogue, angular_radius_rad, gain=1, radiance_scale=None, radius_m=1e8):
    folder=Path(folder)
    folder.mkdir(parents=True,exist_ok=False)
    radius=radius_m
    positions=[];normals=[];colors=[];indices=[];primitives=[]
    for star,source in zip(apparent['stars'],catalogue):
        if star['hip']!=source['hip']:raise ValueError('Apparent/catalogue star identity mismatch')
        direction=star['apparent_direction_gcrs']
        right=normalized(cross(direction,[0,0,1] if abs(direction[2])<.99 else [0,1,0]))
        up=cross(right,direction)
        brightness=min(1,gain*10**(-.4*(source['vmag']+1.44)))
        start=len(positions)
        offsets=[(0,0)]+[(math.cos(i*math.tau/12),math.sin(i*math.tau/12)) for i in range(12)]
        for x,y in offsets:
            positions.append([radius*(direction[k]+math.tan(angular_radius_rad)*(x*right[k]+y*up[k])) for k in range(3)])
            normals.append([-v for v in direction]);colors.append([brightness]*3+[1])
        for i in range(12):indices.extend([start,start+1+i,start+1+(i+1)%12])
        if radiance_scale is not None:
            # Keep weak input in float material parameters. Packed uint8 vertex
            # colours would discard faint stars before exposure is applied.
            primitives.append(dict(positions=positions,normals=normals,indices=indices,
                material=flat_material([brightness*radiance_scale]*3,True)))
            positions=[];normals=[];colors=[];indices=[]
    if radiance_scale is None:
        primitives=[dict(positions=positions,normals=normals,colors=colors,indices=indices,material=flat_material([1,1,1],True))]
    write(folder/'model.glb',primitives)
    manifest=dict(schema_version=1,id='hipparcos-apparent-stars',asset='model.glb',
                  asset_sha256=hashlib.sha256((folder/'model.glb').read_bytes()).hexdigest(),
                  mesh_index=0,license='CC-BY-NC-3.0-IGO',provenance='ESA 1997 SP-1200 / CDS I/239 via NASA HEASARC',
                  body_from_asset=dict(translation_m=[0,0,0],quaternion_xyzw=[0,0,0,1]))
    (folder/'package.json').write_text(json.dumps(manifest,indent=2)+'\n',encoding='utf-8')
    (folder/'LICENSE.txt').write_text('Credit: ESA. ESA, 1997, The Hipparcos and Tycho Catalogues, ESA SP-1200.\nOriginal catalogue: CC BY-NC 3.0 IGO, noncommercial restriction.\nhttps://www.cosmos.esa.int/web/hipparcos/catalogues\nhttps://creativecommons.org/licenses/by-nc/3.0/igo/\nMirror field mapping: https://heasarc.gsfc.nasa.gov/w3browse/star-catalog/hipparcos.html\nBASTION propagates original J1991.25 positions with Astropy/ERFA and creates approximate circular unlit spots.\nNo calibrated PSF or radiometric claim. No ESA/NASA endorsement.\n',encoding='utf-8')
    (folder/'apparent-directions.json').write_text(json.dumps(apparent,indent=2)+'\n',encoding='utf-8')
    (folder/'display-profile.json').write_text(json.dumps(dict(gain=gain,angular_radius_rad=angular_radius_rad,
        geometry_radius_m=radius,
        radiance_scale=radiance_scale,weak_signal_encoding='float material factors' if radiance_scale is not None else 'vertex colours',
        calibration='approximate relative V-band radiance; no spectral/sensor calibration'),indent=2)+'\n',encoding='utf-8')
    return manifest
