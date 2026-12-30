"""GCRF/body/CV → existing UE-local renderer. References: PHYSICAL_RENDER.md."""
import math

S = [[1,0,0],[0,-1,0],[0,0,1]]
# Pinned glTFRuntime default basis: glTF [x,y,z] → UE [-z,x,y].
GLTF_TO_UE = [[0,0,-1],[1,0,0],[0,1,0]]
UE_CAMERA_TO_CV = [[0,1,0],[0,0,-1],[1,0,0]]


def transpose(a):
    return list(map(list,zip(*a)))


def product(a,b):
    return [[sum(a[i][k]*b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def vector(a,v):
    return [sum(x*y for x,y in zip(row,v)) for row in a]


def rotation(q):
    x,y,z,w=q
    return [[1-2*(y*y+z*z),2*(x*y-z*w),2*(x*z+y*w)],
            [2*(x*y+z*w),1-2*(x*x+z*z),2*(y*z-x*w)],
            [2*(x*z-y*w),2*(y*z+x*w),1-2*(x*x+y*y)]]


def rotator(r):
    pitch=math.atan2(r[2][0],math.hypot(r[0][0],r[1][0]))
    if math.hypot(r[0][0],r[1][0])>1e-12:
        yaw,roll=math.atan2(r[1][0],r[0][0]),math.atan2(-r[2][1],r[2][2])
    else:
        yaw,roll=math.atan2(-r[0][1],r[1][1]),0
    return list(map(math.degrees,[pitch,yaw,roll]))


def normalized(v):
    length=math.hypot(*v)
    if length<1e-12:
        raise ValueError('Camera pointing is undefined for coincident positions')
    return [x/length for x in v]


def cross(a,b):
    return [a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]]


def camera_pose(observer, camera, initial_observer, targets):
    rb=rotation(observer['quaternion_body_to_world_xyzw'])
    offset=vector(rb,camera['body_from_camera']['translation_m'])
    center=[a+b for a,b in zip(observer['position_m'],offset)]
    reference=product(rotation(initial_observer['quaternion_body_to_world_xyzw']),rotation(camera['body_from_camera']['quaternion_xyzw']))
    pointing=camera['pointing']
    if pointing['mode']=='inertial_fixed':
        rwc=reference
    elif pointing['mode']=='body_fixed':
        rwc=product(rb,rotation(camera['body_from_camera']['quaternion_xyzw']))
    else:
        target=targets[pointing['target_instance_id']]['position_m']
        forward=normalized([a-b for a,b in zip(target,center)])
        up=[-reference[i][1] for i in range(3)]
        right=cross(forward,up)
        if math.hypot(*right)<1e-10:
            # Deterministic roll fallback when target is parallel to reference up.
            up=min([[1,0,0],[0,1,0],[0,0,1]],key=lambda axis:abs(sum(a*b for a,b in zip(axis,forward))))
            right=cross(forward,up)
        right=normalized(right)
        down=cross(forward,right)
        rwc=transpose([right,down,forward])
    rcw=transpose(rwc)
    transform=[row+[-sum(a*b for a,b in zip(row,center))] for row in rcw]+[[0,0,0,1]]
    width,height=camera['width'],camera['height']
    focal=width/(2*math.tan(math.radians(camera['horizontal_fov_deg'])/2))
    metadata=dict(width=width,height=height,K=[[focal,0,width/2],[0,focal,height/2],[0,0,1]],
                  T_camera_from_world_m=transform,coordinate_frame='CV_X_right_Y_down_Z_forward',pixel_convention='top_left_edges_pixel_centers_half')
    local=dict(position_m=vector(S,offset),rotation_deg=rotator(product(product(S,rwc),UE_CAMERA_TO_CV)),horizontal_fov_deg=camera['horizontal_fov_deg'])
    return local,metadata


def object_pose(state,model,origin):
    rb=rotation(state['quaternion_body_to_world_xyzw'])
    asset=model['body_from_asset']
    offset=vector(rb,asset['translation_m'])
    position=vector(S,[state['position_m'][i]-origin[i]+offset[i] for i in range(3)])
    actor=product(product(product(S,rb),rotation(asset['quaternion_xyzw'])),transpose(GLTF_TO_UE))
    return dict(position_m=position,rotation_deg=rotator(actor))


def in_frame_ids(states, definitions, models, camera):
    """Conservative sphere/frustum overlap; no size, light or occlusion gate.

    Used only to retain an already mask-confirmed event through occlusion.
    The conservative sphere may extend the exit boundary; manifests disclose it.
    """
    transform = camera['T_camera_from_world_m']
    fx, fy = camera['K'][0][0], camera['K'][1][1]
    tx, ty = camera['width']/(2*fx), camera['height']/(2*fy)
    found = set()
    for obj in definitions:
        position = states[obj['instance_id']]['position_m']
        cv = [sum(transform[i][j]*position[j] for j in range(3))+transform[i][3] for i in range(3)]
        model = models[obj['model_id']]
        radius = math.hypot(*model['dimensions_m'])/2 + math.hypot(*model['body_from_asset']['translation_m'])
        if (cv[2]+radius > 0
            and abs(cv[0])-tx*cv[2] <= radius*math.sqrt(1+tx*tx)
            and abs(cv[1])-ty*cv[2] <= radius*math.sqrt(1+ty*ty)):
            found.add(obj['instance_id'])
    return found
