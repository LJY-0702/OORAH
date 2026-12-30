"""Independent Earth/star environment packages; no targets or fictitious mass."""
from datetime import datetime,timezone
import hashlib
import json
import math
from pathlib import Path
import shutil
from adapter.geometry import S,vector,object_pose,normalized,transpose,rotation,cross
from contracts.validate import ContractError,read


def earth_rotation_angle(epoch,time_s):
    utc=datetime.fromisoformat(epoch.replace('Z','+00:00'))
    # Original implementation of IAU ERA formula; approximations explicit in scenario.
    days=(utc-datetime(2000,1,1,12,tzinfo=timezone.utc)).total_seconds()/86400+time_s/86400
    return 2*math.pi*((.7790572732640+1.00273781191135448*days)%1)


class Environment:
    def __init__(self,scenario,base_dir,output):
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
            shutil.copytree(source.parent,folder)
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
            astronomy=self.astronomy.frame(record['timestamp_s'],center,velocity)
            rays=vector(S,[-v for v in astronomy['sun']['geometric_direction_gcrf']])
            light=[math.degrees(math.atan2(rays[2],math.hypot(rays[0],rays[1]))),math.degrees(math.atan2(rays[1],rays[0])),0]
            folder=self.output/'environment'/'apparent'/str(observer_id)/f"{record['frame_index']:06d}"
            folder.mkdir(parents=True,exist_ok=False)
            data_path=folder/'directions.npz'
            np.savez_compressed(data_path,hip=np.asarray([r['hip'] for r in self.catalogue],dtype=np.int32),
                apparent_direction_gcrs=np.asarray([r['apparent_direction_gcrs'] for r in astronomy['stars']],dtype=np.float64))
            display=self.config.get('star_display',dict(gain=1,radius_px=1))
            visible=[];sources=[];focal=camera['K'][0][0]
            for star,source in zip(astronomy['stars'],self.catalogue):
                cv=vector(rcw,star['apparent_direction_gcrs'])
                if cv[2]<=0:continue
                x,y=[focal*cv[i]/cv[2]+camera['K'][i][2] for i in (0,1)]
                margin=display['radius_px']+1
                if -margin<x<camera['width']+margin and -margin<y<camera['height']+margin:
                    visible.append(star);sources.append(source)
            star_package=None
            if visible and display['gain']>0:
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
                star_package=write_star_package(folder/'render-stars',subset,sources,spot_angle,display['gain'],radiance_scale)
            summary={k:v for k,v in astronomy.items() if k!='stars'}
            summary.update(directions_file=str(data_path.relative_to(self.output)).replace('\\','/'),
                directions_sha256=hashlib.sha256(data_path.read_bytes()).hexdigest(),
                stars_in_catalogue=len(self.catalogue),stars_in_camera=len(visible),
                render_stars_emitted=bool(star_package),camera_center_gcrf_m=center,camera_velocity_gcrf_m_s=velocity)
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
                path.write_text(json.dumps(value,indent=2)+'\n',encoding='utf-8')
