"""Where a body-fixed camera points on its satellite, relative to the orbit: tilt above the local horizontal and azimuth."""
import copy
import math

import numpy as np

from blocks.ideal_geometry import quat_matrix
from dynamics.orbital_elements import quaternion_from_matrix


def local_axes(position, velocity):
    """Rows: horizontal forward (along the motion), orbit normal, up."""
    r, v = np.asarray(position, float), np.asarray(velocity, float)
    up = r/np.linalg.norm(r); normal = np.cross(r, v); normal /= np.linalg.norm(normal)
    return np.stack([np.cross(normal, up), normal, up])


def mount(observers, mounting):
    """Copies of the observers with camera i at tilt tilt_deg[i % len] and azimuth i*azimuth_step_deg.

    Azimuth 0 looks forward, 90 deg along the orbit normal; the top of the image points up. Bodies that turn once per
    orbit about the orbit normal keep these angles."""
    out = copy.deepcopy(observers); tilts = mounting['tilt_deg']
    for i, o in enumerate(out):
        s = o['initial_state']; tilt = math.radians(tilts[i % len(tilts)]); azimuth = math.radians(i*mounting['azimuth_step_deg'] % 360)
        level = np.array([math.cos(azimuth), math.sin(azimuth), 0.0])
        ahead = math.cos(tilt)*level + np.array([0, 0, math.sin(tilt)])
        right = np.array([math.sin(azimuth), -math.cos(azimuth), 0.0]); camera = np.stack([right, np.cross(ahead, right), ahead], axis=1)
        world = local_axes(s['position_m'], s['velocity_m_s']).T @ camera
        o['camera']['body_from_camera']['quaternion_xyzw'] = [float(x) for x in quaternion_from_matrix(quat_matrix(s['quaternion_body_to_world_xyzw']).T @ world)]
    return out
