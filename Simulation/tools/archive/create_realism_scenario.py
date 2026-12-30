"""One-frame synthetic daytime orbit placement, with real celestial directions."""
import json
import math
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.astronomy import Astronomy
from adapter.geometry import rotation,vector

scene=json.loads((ROOT/'scenarios/observer-aware-sky-demo.json').read_text(encoding='utf-8-sig'))
sky=ROOT/'environment-packages/hipparcos-starfield'
rows=json.loads((sky/'catalogue.json').read_text())
sun=Astronomy(sky/'de440s.bsp',rows[:1],scene['epoch_utc']).frame(0,[0,0,0],[0,0,0])['sun']['position_gcrf_m']
origin=scene['observers'][0]['initial_state']['position_m']
angle=math.atan2(sun[1],sun[0])-math.atan2(origin[1],origin[0])
z,w=math.sin(angle/2),math.cos(angle/2);r=rotation([0,0,z,w])
for obj in scene['objects']+scene['observers']:
    state=obj['initial_state']
    for key in ('position_m','velocity_m_s'):state[key]=vector(r,state[key])
    x,y,a,b=state['quaternion_body_to_world_xyzw']
    state['quaternion_body_to_world_xyzw']=[w*x-z*y,w*y+z*x,w*a+z*b,w*b-z*a]
scene['scenario_id']='realistic-daylight-preview';scene['duration_s']=1/30
scene['observers'][0]['camera'].update(width=1024,height=1024)
scene['environment'].update(earth_manifest='../environment-packages/wgs84-viirs-earth/package.json',
    moon_manifest='../environment-packages/physical-moon/package.json',
    star_display=dict(gain=1,radius_px=1,normalization='relative_solar_v',solar_reference_intensity=5),
    illumination=dict(exposure_bias_ev=2,sun_intensity=5,atmosphere_enabled=True))
scene['dynamics']['approximations'].append('Synthetic initial orbit rotated around inertial Z toward actual ephemeris Sun for one daytime visual preview; not a real satellite orbit')
(ROOT/'scenarios/realistic-daylight-preview.json').write_text(json.dumps(scene,indent=2)+'\n',encoding='utf-8')
print('One-frame daytime preview scenario written; Sun aligned by changing synthetic initial conditions, not by replacing ephemeris')
