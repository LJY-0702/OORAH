"""Independent Earth/star environment packages; no targets or fictitious mass."""
from datetime import datetime,timezone
import hashlib
import json
import math
from pathlib import Path
import shutil
from adapter.fsutil import link_tree
from adapter.geometry import S,vector,object_pose,normalized,transpose,rotation,cross
from contracts.validate import ContractError,read


def earth_rotation_angle(epoch,time_s):
    utc=datetime.fromisoformat(epoch.replace('Z','+00:00'))
    # Original implementation of IAU ERA formula; approximations explicit in scenario.
    days=(utc-datetime(2000,1,1,12,tzinfo=timezone.utc)).total_seconds()/86400+time_s/86400
    return 2*math.pi*((.7790572732640+1.00273781191135448*days)%1)


class Environment:
    def __init__(self,scenario,base_dir,output,persistent=False,full_sky=False):
        self.persistent=persistent;self.persistent_sky={};self.full_sky=full_sky
        self.fixed_stars=full_sky
        self.frame_count=0;self.max_persistent_error_px=0.0
        self.config=scenario.get('environment');self.epoch=scenario['epoch_utc'];self.packages=[];self.frames=[]
        if not self.config:return
        roles=[('earth','earth_manifest'),('starfield','starfield_manifest')]
        if 'moon_manifest' in self.config:roles.append(('moon','moon_manifest'))
        for role,key in roles:
            relative=Path(self.config[key])
            if relative.is_absolute():raise ContractError('environment/'+key,'Use relative package manifests')
            source=(base_dir/relative).resolve();package=read(source);asset=Path(package['asset'])
            asset_path=(source.parent/asset).resolve()
            if asset.is_absolute() or not asset_path.is_relative_to(source.parent) or not asset_path.is_file():raise ContractError(source,'Background asset must exist inside its package')
            if hashlib.sha256(asset_path.read_bytes()).hexdigest()!=package['asset_sha256']:raise ContractError(source,'Background asset SHA-256 mismatch')
            if not (source.parent/'LICENSE.txt').is_file():raise ContractError(source,'Background license/credit notice is missing')
            folder=output/'environment'/role
            link_tree(source.parent,folder)
            self.packages.append(dict(role=role,model=package,path=str(folder/'package.json'),source_sha256=hashlib.sha256(source.read_bytes()).hexdigest()))
        self.sun=normalized(self.config['sun_direction_gcrf'])
        self.astronomy=None;self.output=output
        if self.config['starfield_reference']=='Hipparcos_J1991.25_observer_GCRS':
            from adapter.astronomy import Astronomy
            sky=next(p for p in self.packages if p['role']=='starfield')
            folder=Path(sky['path']).parent
            parameters=sky['model'].get('astronomy')
            if not parameters:raise ContractError(sky['path'],'Observer-aware stars require original-epoch catalogue and local ephemeris')
            for name in ('catalogue','kernel'):
                path=(folder/parameters[name]).resolve()
                if not path.is_relative_to(folder) or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=parameters[name+'_sha256']:
                    raise ContractError(sky['path'],'Astronomy source missing or hash mismatch: '+name)
            self.catalogue=json.loads((folder/parameters['catalogue']).read_text())
            self.astronomy=Astronomy(folder/parameters['kernel'],self.catalogue,self.epoch)
        rays=vector(S,[-v for v in self.sun])
        self.light=[math.degrees(math.atan2(rays[2],math.hypot(rays[0],rays[1]))),math.degrees(math.atan2(rays[1],rays[0])),0]
        local=json.loads(json.dumps(scenario))
        for role,key in roles:local['environment'][key]=f'environment/{role}/package.json'
        (output/'scenario.json').write_text(json.dumps(local,indent=2)+'\n',encoding='utf-8')
        (output/'DATASET-LICENSE.txt').write_text('Demo RGB/video and HYG-derived star geometry: CC BY-SA 4.0. https://creativecommons.org/licenses/by-sa/4.0/\nHYG v4.1 by David Nash/astronexus; BASTION modifications. NASA/Kenney source notices retained in packages. No NASA endorsement.\nTruth/metadata describe a BASTION synthetic scene, not an observation of the named real spacecraft.\n',encoding='utf-8')
        if self.astronomy:
            (output/'DATASET-LICENSE.txt').write_text('Star catalogue and derived stellar geometry: ESA Hipparcos, ESA 1997 SP-1200, CC BY-NC 3.0 IGO. Credit: ESA.\nhttps://creativecommons.org/licenses/by-nc/3.0/igo/\nNoncommercial source restriction is disclosed for this research dataset; unrestricted commercial use is not established.\nNASA/Kenney and other package source notices remain separate. No NASA/ESA endorsement.\nSynthetic truth is BASTION output, not a real spacecraft observation.\n',encoding='utf-8')

    def frame(self,record,origin,observer_id=None,observer=None,camera=None):
        if not self.config:return {}
        angle=earth_rotation_angle(self.epoch,record['timestamp_s']);result=[]
        astronomy=None;light=self.light;profile=None
        if self.astronomy:
            if observer is None or camera is None:raise ContractError('environment/astronomy','Camera pose and observer navigation are required')
            from assets.apparent_stars import write_star_package
            import numpy as np
            transform=camera['T_camera_from_world_m'];rcw=[r[:3] for r in transform[:3]]
            center=vector(transpose(rcw),[-r[3] for r in transform[:3]])
            offset=[a-b for a,b in zip(center,origin)]
            omega=vector(rotation(observer['quaternion_body_to_world_xyzw']),observer['angular_velocity_body_rad_s'])
            extra_velocity=cross(omega,offset)
            velocity=[a+b for a,b in zip(observer['velocity_m_s'],extra_velocity)]
            astronomy=self.astronomy.frame(record['timestamp_s'],center,velocity,fixed_stars=self.fixed_stars)
            rays=vector(S,[-v for v in astronomy['sun']['geometric_direction_gcrf']])
            light=[math.degrees(math.atan2(rays[2],math.hypot(rays[0],rays[1]))),math.degrees(math.atan2(rays[1],rays[0])),0]
            folder=self.output/'environment'/'apparent'/str(observer_id)/f"{record['frame_index']:06d}"
            folder.mkdir(parents=True,exist_ok=self.full_sky)
            data_path=folder/'directions.npz'
            hips=np.asarray([r['hip'] for r in self.catalogue],dtype=np.int32)
            directions=np.asarray([r['apparent_direction_gcrs'] for r in astronomy['stars']],dtype=np.float64)
            if data_path.exists():
                with np.load(data_path) as saved:
                    if not np.array_equal(saved['hip'],hips) or not np.array_equal(saved['apparent_direction_gcrs'],directions):
                        raise ContractError(data_path,'Same frozen observer/time has different star directions')
            else:
                np.savez_compressed(data_path,hip=hips,apparent_direction_gcrs=directions)
            display=self.config.get('star_display',dict(gain=1,radius_px=1))
            visible=[];sources=[];focal=camera['K'][0][0]
            for star,source in (() if self.fixed_stars else zip(astronomy['stars'],self.catalogue)):
                cv=vector(rcw,star['apparent_direction_gcrs'])
                if cv[2]<=0:continue
                x,y=[focal*cv[i]/cv[2]+camera['K'][i][2] for i in (0,1)]
                margin=64 if self.persistent and observer_id not in self.persistent_sky else display['radius_px']+1
                if -margin<x<camera['width']+margin and -margin<y<camera['height']+margin:
                    visible.append(star);sources.append(source)
            star_package=None;radiance_scale=None;stellar_error=0.0
            sky_key='fleet' if self.full_sky else observer_id
            cached=self.persistent_sky.get(sky_key)
            if cached and self.fixed_stars:
                star_package=cached['package'];folder=cached['folder'];radiance_scale=cached['radiance_scale']
            elif cached:
                current={s['hip']:s for s in astronomy['stars']}
                visible_hips={s['hip'] for s in visible}
                if not {s['hip'] for s in visible}.issubset(cached['directions']):
                    raise ContractError('environment/persistent_stars','A star entered beyond the initial 64-pixel sky margin; extend persistent geometry before using this camera path')
                for hip,direction in cached['directions'].items():
                    # Full-sky geometry still contains every star. The existing
                    # error gate checks only currently visible stars; exclude
                    # other IDs before doing their two camera projections.
                    if self.full_sky and hip not in visible_hips:continue
                    old=vector(rcw,direction);new=vector(rcw,current[hip]['apparent_direction_gcrs'])
                    if min(old[2],new[2])>0 and (not self.full_sky or hip in visible_hips):
                        stellar_error=max(stellar_error,math.hypot(*(focal*(old[i]/old[2]-new[i]/new[2]) for i in (0,1))))
                if stellar_error>1:
                    raise ContractError('environment/persistent_stars','Frozen apparent star geometry exceeded the one-pixel short-run bound')
                star_package=cached['package'];folder=cached['folder'];radiance_scale=cached['radiance_scale']
            elif (visible or self.full_sky) and display['gain']>0:
                if self.full_sky:
                    visible=astronomy['stars'];sources=self.catalogue
                subset=dict(astronomy,stars=visible)
                spot_angle=math.atan(display['radius_px']/focal)
                radiance_scale=None
                if display.get('normalization')=='relative_solar_v':
                    # NASA Sun Fact Sheet V(1,0)=-26.74; magnitude flux law.
                    # White V-band proxy, polygon spot solid angle; this is a
                    # relative illumination approximation, not a sensor model.
                    solar_v=-26.74+5*math.log10(astronomy['sun']['observer_distance_m']/149597870700)
                    solid_angle=6*math.sin(math.tau/12)*math.tan(spot_angle)**2
                    radiance_scale=display.get('solar_reference_intensity',5)*10**(-.4*(-1.44-solar_v))/solid_angle
                if self.fixed_stars:
                    from assets.fixed_star_cube import write_fixed_star_cube
                    star_package=write_fixed_star_cube(folder/'render-stars',subset,sources,spot_angle,display['gain'])
                    radiance_scale=None
                else:
                    star_package=write_star_package(folder/'render-stars',subset,sources,spot_angle,display['gain'],radiance_scale,
                        radius_m=5e10 if self.persistent else 1e8)
                if self.persistent:
                    self.persistent_sky[sky_key]=dict(package=star_package,folder=folder,radiance_scale=radiance_scale,
                        directions={s['hip']:s['apparent_direction_gcrs'] for s in visible})
            if self.persistent and sky_key not in self.persistent_sky:
                self.persistent_sky[sky_key]=dict(package=None,folder=folder,radiance_scale=None,directions={})
            summary={k:v for k,v in astronomy.items() if k!='stars'}
            if self.persistent:
                summary.update(persistent_star_geometry=True,persistent_star_projection_error_px=stellar_error,
                    persistent_star_projection_limit_px=1,initial_sky_margin_px=64)
            if self.fixed_stars:
                summary.update(star_background='fixed_six_png_cube_faces',fixed_world_axes=True,
                    persistent_star_projection_error_px=None,persistent_star_projection_limit_px=None,
                    stars_in_camera_not_recomputed=True)
            summary.update(directions_file=str(data_path.relative_to(self.output)).replace('\\','/'),
                directions_sha256=hashlib.sha256(data_path.read_bytes()).hexdigest(),
                stars_in_catalogue=len(self.catalogue),stars_in_camera=len(visible),
                render_stars_emitted=bool(star_package),camera_center_gcrf_m=center,camera_velocity_gcrf_m_s=velocity)
            if self.fixed_stars:summary['stars_in_camera']=None
            if star_package:summary['star_radiance_scale']=radiance_scale
            if 'illumination' in self.config:
                settings=self.config['illumination']
                moon=astronomy['moon'];sun=astronomy['sun']
                moon_rays=vector(S,[-v for v in moon['geometric_direction_gcrf']])
                moon_rotation=[math.degrees(math.atan2(moon_rays[2],math.hypot(moon_rays[0],moon_rays[1]))),math.degrees(math.atan2(moon_rays[1],moon_rays[0])),0]
                sun_at_moon=normalized([a-b for a,b in zip(sun['position_gcrf_m'],moon['position_gcrf_m'])])
                moon_to_camera=[-v for v in moon['geometric_direction_gcrf']]
                phase=math.acos(max(-1,min(1,sum(a*b for a,b in zip(sun_at_moon,moon_to_camera)))))
                lambert=(math.sin(phase)+(math.pi-phase)*math.cos(phase))/math.pi
                lunar_ratio=.12*(1737400/moon['observer_distance_m'])**2*lambert
                # Point-source Earth shadow at this camera, using equatorial
                # bounding sphere. Partial eclipses and per-object shadows are
                # explicitly unsupported; do not silently claim eclipse truth.
                sun_direction=sun['geometric_direction_gcrf']
                behind=sum(a*b for a,b in zip(center,sun_direction))<0
                impact=math.hypot(*cross(center,sun_direction))
                camera_in_shadow=behind and impact<6378137
                # Global directional illumination must still light Earth's
                # visible sunlit limb even when the camera is in its shadow.
                # Shadow state is exported; local target eclipse attenuation
                # is not implemented by this uniform-light display model.
                solar_intensity=settings['sun_intensity']
                profile=dict(exposure_bias_ev=settings['exposure_bias_ev'],sun_intensity=solar_intensity,
                    moon_intensity=settings['sun_intensity']*lunar_ratio,moon_rotation_deg=moon_rotation,
                    atmosphere_enabled=settings['atmosphere_enabled'],atmosphere_center_m=vector(S,[-v for v in origin]),
                    # Spherical scattering ground must stay below all WGS84
                    # triangles, or per-pixel transmittance blacks out terrain.
                    # 6356 km includes the documented tessellation clearance.
                    atmosphere_radius_km=6356.0)
                profile['film_toe']=settings.get('film_toe',.55)
                profile['target_shadow_mode']=settings.get('target_shadow_mode','none')
                if settings.get('earthshine_enabled',False):
                    from adapter.earthshine import disk_lights
                    lights,earthshine=disk_lights(center,sun['position_gcrf_m'],solar_intensity)
                    profile['earthshine_lights']=lights
                    summary['earthshine']=earthshine
                summary.update(lunar_phase_angle_rad=phase,lunar_lambert_flux_ratio=lunar_ratio,
                    camera_in_approximate_earth_solar_shadow=camera_in_shadow,
                    local_eclipse_attenuation_implemented=False,render_profile=profile)
        for package in self.packages:
            if self.astronomy and package['role']=='starfield':
                if star_package:
                    pose=object_pose(dict(position_m=center,quaternion_body_to_world_xyzw=[0,0,0,1]),star_package,origin)
                    result.append(dict(package=str(folder/'render-stars/package.json'),required=True,**pose))
                continue
            if package['role']=='moon':
                if not astronomy:raise ContractError('environment/moon','Moon package requires observer-aware astronomy')
                state=dict(position_m=astronomy['moon']['position_gcrf_m'],quaternion_body_to_world_xyzw=[0,0,0,1])
            elif package['role']=='earth':state=dict(position_m=[0,0,0],quaternion_body_to_world_xyzw=[0,0,math.sin(angle/2),math.cos(angle/2)])
            else:state=dict(position_m=origin,quaternion_body_to_world_xyzw=[0,0,0,1])
            pose=object_pose(state,package['model'],origin)
            result.append(dict(package=package['path'],required=True,**pose))
        self.frames.append(dict(observer_id=observer_id,frame_index=record['frame_index'],timestamp_s=record['timestamp_s'],earth_rotation_angle_rad=angle,render_origin_gcrf_m=list(origin)))
        if astronomy:self.frames[-1]['astronomy']=summary
        self.frame_count+=1
        self.max_persistent_error_px=max(self.max_persistent_error_px,stellar_error if astronomy else 0.0)
        if self.full_sky:self.frames=self.frames[-1:]
        replay=dict(backgrounds=result,light_rotation_deg=light)
        if profile:replay['render_profile']=profile
        return replay

    def save(self,output):
        if self.config:
            (output/'environment.json').write_text(json.dumps(dict(config=self.config,packages=self.packages,frames=self.frames,
                render_display_profile=dict(exposure_mode='manual',physical_camera_exposure=False,exposure_compensation_ev=3,directional_light_intensity=5,cast_shadows=False),
                approximations=['UTC treated as UT1 (DUT1=0)','CIRS Earth-rotation axes approximated by GCRF; no EOP/polar motion/precession/nutation','HYG fixed J2000; no proper motion/parallax/aberration','Earth uses unlit historical mosaic; no day/night illumination','Fixed configured sun direction and nominal display exposure; no solar ephemeris, atmosphere or sensor photometry']),indent=2)+'\n',encoding='utf-8')
            if self.astronomy:
                path=output/'environment.json';value=json.loads(path.read_text())
                value['approximations']=['Earth orientation UTC≈UT1, CIRS≈GCRF; no EOP/polar motion/precession/nutation',
                    'Observer-aware Hipparcos GCRS directions: space motion, parallax, annual/satellite aberration, solar deflection',
                    'Missing radial velocities assumed zero; catalogue errors retained, not propagated; incomplete positive-parallax sample',
                    'Star circular spots/gain and optional solar-relative V-band radiance are approximate; no calibrated spectral response, PSF or sensor radiometry',
                    'Earth is historical surface/cloud appearance, not current weather; surface material comes from selected package',
                    'Sun same-time geometric direction; Moon weak light uses nominal albedo 0.12 and Lambert phase/distance approximation',
                    'Light intensity/exposure are display parameters, not calibrated lux or sensor radiometry',
                    'Point-source Earth shadow uses equatorial sphere at camera only; no partial eclipse, lunar eclipse or per-object light shadow truth',
                    'Native atmosphere is spherical with 6356 km ground radius/60 km layer below the WGS84 terrain; density versus geodetic altitude is approximate',
                    'Untextured Moon uses geometric same-time position; apparent disc light-time/aberration/libration not implemented']
                if 'illumination' in self.config:value['render_display_profile']=self.config['illumination']
                if self.fixed_stars:
                    value['approximations'][1]='Fixed reference-capture Hipparcos directions baked once into six PNG faces; no subsequent stellar motion, parallax, annual/satellite aberration'
                    value['fixed_star_background']=True
                path.write_text(json.dumps(value,indent=2)+'\n',encoding='utf-8')
