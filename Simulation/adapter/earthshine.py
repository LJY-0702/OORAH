"""Finite-disk Lambertian Earth irradiance quadrature, relative to solar light.

Nominal grey spherical Earth; no measured spectral/cloud/ocean BRDF. A Bond
albedo of 0.294 is adopted as a constant Lambert reflectance approximation,
not substituted for NASA's different geometric albedo. Lights affect targets
only; they are not ambient illumination of the sky or of the Earth itself.
"""
import math
from adapter.geometry import cross, normalized, vector, S

RADIUS_M=6371000.0
REFLECTANCE=0.294


def disk_lights(camera_gcrf_m,sun_position_gcrf_m,solar_intensity,radial=8,azimuthal=8):
    distance=math.hypot(*camera_gcrf_m)
    if distance<=RADIUS_M:
        raise ValueError('Earthshine quadrature requires a camera above its nominal sphere')
    axis=normalized([-x for x in camera_gcrf_m])
    right=normalized(cross(axis,[0,0,1] if abs(axis[2])<.99 else [0,1,0]))
    up=cross(right,axis)
    minimum_cos=math.sqrt(1-(RADIUS_M/distance)**2)
    solid_angle=2*math.pi*(1-minimum_cos)
    weight=solid_angle/(radial*azimuthal)
    lights=[]
    for ring in range(radial):
        mu=minimum_cos+(1-minimum_cos)*(ring+.5)/radial
        sine=math.sqrt(1-mu*mu)
        for index in range(azimuthal):
            phi=2*math.pi*(index+.5)/azimuthal
            direction=[mu*axis[k]+sine*(math.cos(phi)*right[k]+math.sin(phi)*up[k]) for k in range(3)]
            dot=sum(camera_gcrf_m[k]*direction[k] for k in range(3))
            length=-dot-math.sqrt(max(0,dot*dot-(distance*distance-RADIUS_M**2)))
            surface=[camera_gcrf_m[k]+length*direction[k] for k in range(3)]
            normal=normalized(surface)
            sun=normalized([sun_position_gcrf_m[k]-surface[k] for k in range(3)])
            incident=max(0,sum(normal[k]*sun[k] for k in range(3)))
            ratio=REFLECTANCE/math.pi*incident*weight
            rays=vector(S,[-x for x in direction])
            rotation=[math.degrees(math.atan2(rays[2],math.hypot(rays[0],rays[1]))),math.degrees(math.atan2(rays[1],rays[0])),0]
            lights.append(dict(rotation_deg=rotation,intensity=solar_intensity*ratio,
                source_direction_gcrf=direction,solar_relative_radiance_solid_angle=ratio))
    return lights,dict(method='finite_disk_midpoint_Lambert_sphere',nominal_radius_m=RADIUS_M,
        constant_lambert_reflectance=REFLECTANCE,samples=radial*azimuthal,solid_angle_sr=solid_angle,
        sum_solar_relative_radiance_solid_angle=sum(x['solar_relative_radiance_solid_angle'] for x in lights),
        source='NASA Earth Fact Sheet, 2024-11-15: mean radius 6371 km, Bond albedo .294',
        limitations='Grey Lambert approximation, camera-local for nearby targets; no cloud/ocean BRDF, target self-shadow or spectral calibration')
