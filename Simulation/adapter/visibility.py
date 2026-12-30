"""Conservative frustum explanation; inferred occlusion is labelled as such."""
import itertools
from adapter.geometry import rotation,vector


def explain_visibility(pixel_count,state,model,camera):
    if pixel_count:return 'visible','pixel_mask'
    orientation=rotation(state['quaternion_body_to_world_xyzw'])
    transform=camera['T_camera_from_world_m'];corners=[]
    for signs in itertools.product((-1,1),repeat=3):
        body=[s*d/2 for s,d in zip(signs,model['dimensions_m'])]
        offset=vector(orientation,body)
        world=[a+b for a,b in zip(state['position_m'],offset)]
        corners.append([sum(row[i]*world[i] for i in range(3))+row[3] for row in transform[:3]])
    fx,fy=camera['K'][0][0],camera['K'][1][1]
    cx,cy=camera['K'][0][2],camera['K'][1][2]
    width,height=camera['width'],camera['height']
    planes=[lambda p:p[2],lambda p:fx*p[0]+cx*p[2],lambda p:(width-cx)*p[2]-fx*p[0],
            lambda p:fy*p[1]+cy*p[2],lambda p:(height-cy)*p[2]-fy*p[1]]
    if any(all(plane(p)<=0 for p in corners) for plane in planes):return 'out_of_view','frustum_bounds'
    if all(p[2]>.1 for p in corners) and all(all(plane(p)>0 for p in corners) for plane in planes):
        xy=[[fx*p[0]/p[2]+cx,fy*p[1]/p[2]+cy] for p in corners]
        if all(max(p[i] for p in xy)-min(p[i] for p in xy)>=2 for i in (0,1)):
            return 'occluded','frustum_and_mask_inference'
    return 'unknown','undetermined'
