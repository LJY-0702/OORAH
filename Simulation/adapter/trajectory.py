"""GMAT trajectory precomputation and bounded cubic Hermite sampling."""
import json
import math
import os
from pathlib import Path
import struct
import time
import numpy as np
from contracts.validate import read,validate
from dynamics.gmat_orbits import GmatOrbits
from adapter.solar_system import SolarSystem
from adapter.live_world import atomic_json
from adapter.provenance import progress

HEADER=struct.Struct('<8sIIQdd')

# Safety factor for Hermite error bounds when third-body (Sun/Moon) forces
# are active. The factor 1.5 widens vmax, acc, and hermite upper bounds to
# account for perturbation accelerations not captured by the two-body formula.
# inference: no project-validated measurement; chosen conservatively.
THIRD_BODY_SAFETY = 1.5


def _conic_bounds(r_vec, v_vec, mu, third_body):
    """Return (vmax, acc, hermite_fourth_coeff, e, q_m) for any conic section.

    Uses perigee distance q = h²/(mu*(1+e)) which is valid for e>=0,
    including hyperbolic orbits (e>1).
    """
    r = np.linalg.norm(r_vec)
    v2 = float(np.dot(v_vec, v_vec))
    h_vec = np.cross(r_vec, v_vec)
    h2 = float(np.dot(h_vec, h_vec))
    # eccentricity vector: e_vec = ((v·v - mu/|r|)*r - (r·v)*v) / mu
    e_vec = ((v2 - mu / r) * r_vec - float(np.dot(r_vec, v_vec)) * v_vec) / mu
    e = float(np.linalg.norm(e_vec))
    # perigee distance, valid for bound (0<=e<1) and hyperbolic (e>1)
    q = h2 / (mu * (1.0 + e))
    vmax = math.sqrt(mu * (1.0 + e) / q)
    acc = mu / q ** 2
    # fourth-derivative coefficient (unchanged from original formula)
    fourth = 24 * mu * vmax * vmax / q ** 4 + 4 * mu * mu / q ** 5
    if third_body:
        vmax *= THIRD_BODY_SAFETY
        acc *= THIRD_BODY_SAFETY
        fourth *= THIRD_BODY_SAFETY
    return vmax, acc, fourth, e, q


def build(scenario_path,output,duration,step=2):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    scenario_path=Path(scenario_path).resolve();s=read(scenario_path);validate(s,scenario_path,scenario_path.parent,True)
    if duration<=0 or step<=0 or not math.isfinite(duration+step):raise ValueError('Finite positive duration and sample step required')

    # --- force_model check: must happen before any GMAT computation ---
    force_model = s['dynamics'].get('force_model', 'point_mass')
    if force_model in ('j2', 'full'):
        raise NotImplementedError(
            f'force_model {force_model} is not implemented in v1 (尚未實作)'
        )

    step=duration/math.ceil(duration/step)
    if abs(step*s['fps']-round(step*s['fps']))>1e-8:raise ValueError('Trajectory knots must lie on the world time grid')
    objects=s['objects'];observers=s['observers']
    entries=objects+observers;n=len(entries);count=round(duration/step)+1
    models={m['model_id']:read(scenario_path.parent/m['manifest']) for m in s['model_packages']}
    mu=s['dynamics']['gravity_mu_m3_s2']

    # --- determine which objects get third-body (Sun+Moon) forces ---
    THIRD_BODY_CLASSES = {'hyperbolic', 'comet'}
    third_body_indices = set()
    for oi, obj in enumerate(objects):
        if obj.get('orbit_class') in THIRD_BODY_CLASSES:
            third_body_indices.add(oi)
    # observers never get third-body (index offset by len(objects))
    third_body_entity_indices = sorted(third_body_indices)  # entity indices into objects list

    # --- compute bounds for every entry ---
    bounds = []
    for ei, entry in enumerate(entries):
        state=entry['initial_state'];r=np.asarray(state['position_m']);v=np.asarray(state['velocity_m_s'])
        # ei < len(objects) means it is an object; check third_body membership
        is_third_body = (ei in third_body_indices)
        vmax, acc, fourth, e, q = _conic_bounds(r, v, mu, is_third_body)
        hermite_err = fourth * step ** 4 / 384
        if hermite_err > 0.01:
            raise ValueError(
                f'hermite_position_error_bound_m={hermite_err:.6g} exceeds 0.01 for entity index {ei}'
            )
        bounds.append(dict(
            max_speed_m_s=vmax,
            max_acceleration_m_s2=acc,
            hermite_position_error_bound_m=hermite_err,
            e=e,
            q_m=q,
            third_body=is_third_body,
        ))

    sky=read(scenario_path.parent/s['environment']['starfield_manifest']);base=(scenario_path.parent/s['environment']['starfield_manifest']).resolve().parent
    solar=SolarSystem(base/sky['astronomy']['kernel'],s['epoch_utc'],require_centers=('sun','earth','moon'))

    # --- split entities into two groups: no-third-body and third-body ---
    # Group 0: entities without third-body forces (all observers + non-hyp/comet objects)
    # Group 1: entities with third-body forces (hyperbolic/comet objects)
    # Entity order in trajectory.bin: objects[0..N-1], observers[0..M-1], sun, moon  (unchanged)
    group0_indices = [ei for ei in range(len(objects)) if ei not in third_body_indices]  # object indices
    group0_observer_indices = list(range(len(objects), len(entries)))  # all observers
    group1_indices = sorted(third_body_indices)  # object indices with third-body

    # Build the two propagator groups (each is a list of (entity_index, entry) pairs)
    # group_a: no third-body
    group_a_pairs = [(ei, entries[ei]) for ei in group0_indices] + [(ei, entries[ei]) for ei in group0_observer_indices]
    # group_b: third-body (may be empty)
    group_b_pairs = [(ei, entries[ei]) for ei in group1_indices]

    groups_def = []
    if group_a_pairs:
        groups_def.append((False, group_a_pairs))
    if group_b_pairs:
        groups_def.append((True, group_b_pairs))

    total_groups = len(groups_def)

    # Prepare output file: write to a .tmp first, then atomically replace.
    # This ensures that if output/trajectory.bin is a hard-link to another
    # file, we never overwrite it in-place (which would corrupt the linked file).
    # Windows: numpy memmap must be released (del mm) before os.replace works.
    path = output / 'trajectory.bin'
    tmp_path = output / 'trajectory.bin.tmp'
    total = n + 2  # entities + sun + moon
    with tmp_path.open('wb') as f:
        f.write(HEADER.pack(b'BSTTRJ02', 2, total, count, step, duration))
        # size the file without materialising it in RAM (long runs are many GB)
        f.truncate(HEADER.size + count * total * 6 * 8)

    mm = np.memmap(tmp_path, dtype='<f8', mode='r+', offset=HEADER.size, shape=(count, total, 6))

    started = time.monotonic()
    groups_timing = []
    (output.parent / 'world').mkdir(exist_ok=True)  # progress.json lives beside the native folder

    for gi, (use_third_body, pairs) in enumerate(groups_def):
        g_started = time.monotonic()
        entity_indices = [p[0] for p in pairs]
        group_entries = [p[1] for p in pairs]

        backend = GmatOrbits(
            [('body', idx, e['initial_state'], None) for idx, e in pairs],
            s['epoch_utc'], mu, third_body=use_third_body
        )

        for i in range(count):
            t = i * step
            if i == 0:
                states_list = [e['initial_state']['position_m'] + e['initial_state']['velocity_m_s']
                               for e in group_entries]
                states = np.asarray(states_list)
            else:
                states = np.asarray(backend.step(t - backend.time))

            mm[i, entity_indices, :] = states

            # progress per group
            completed_samples = gi * count + (i + 1)
            total_samples = total_groups * count
            trajectory_percent = 100.0 * completed_samples / total_samples
            if i % 100 == 0 or i == count - 1:
                atomic_json(output.parent / 'world/progress.json', dict(
                    status='precomputing', phase='GMAT trajectory',
                    elapsed_s=0, total_s=duration,
                    trajectory_elapsed_s=t,
                    trajectory_percent=trajectory_percent,
                    wall_s=time.monotonic() - started,
                    observer_count=len(s['observers']),
                    population=len(s['objects']),
                    group=gi, groups=total_groups,
                ))
                progress('計算軌跡', completed_samples, total_samples)

        g_elapsed = time.monotonic() - g_started
        groups_timing.append(dict(entity_count=len(pairs), elapsed_s=g_elapsed))
        # backend goes out of scope here; next iteration constructs a new GmatOrbits

    # Fill sun and moon columns (indices n and n+1) using SolarSystem ephemeris
    for i in range(count):
        t = i * step
        snapshot = solar.snapshot(round(t * s['fps']), s['fps'])
        bodies = {b['body_id']: b for b in snapshot['bodies']}
        earth = bodies['earth']
        for col_offset, name in enumerate(('sun', 'moon')):
            b = bodies[name]
            mm[i, n + col_offset, :] = [
                a - e for a, e in zip(
                    b['position_m'] + b['velocity_m_s'],
                    earth['position_m'] + earth['velocity_m_s']
                )
            ]

    mm.flush()
    del mm

    # Atomically replace: on Windows, memmap must be fully released before replace.
    os.replace(tmp_path, path)

    solar.close()

    # forces description
    if group_b_pairs:
        forces_str = 'earth point mass; hyperbolic/comet objects add Sun and Luna point masses (GMAT built-in ephemeris)'
    else:
        forces_str = 'earth point mass'

    report = dict(
        status='completed', schema_version=2, samples=count, entities=total,
        physical_entities=n, step_s=step, duration_s=duration,
        producer='NASA GMAT R2026a / PrinceDormand78; geocentric Sun/Moon from local ephemeris',
        interpolation='cubic Hermite position and analytic derivative',
        bounds=bounds, wall_s=time.monotonic() - started,
        bytes=path.stat().st_size, scene_id=s['scenario_id'],
        force_model=force_model,
        third_body_entities=third_body_entity_indices,
        forces=forces_str,
        groups=groups_timing,
    )
    atomic_json(output / 'manifest.json', report)
    return report


class Trajectory:
    def __init__(self,path):
        with Path(path).open('rb') as f:magic,version,self.n,self.count,self.step,self.duration=HEADER.unpack(f.read(HEADER.size))
        if magic!=b'BSTTRJ02' or version!=2:raise ValueError('Unknown trajectory format')
        if Path(path).stat().st_size!=HEADER.size+self.count*self.n*6*8:raise ValueError('Truncated trajectory')
        self.states=np.memmap(path,dtype='<f8',mode='r',offset=HEADER.size,shape=(self.count,self.n,6))

    def at(self,t):
        if not 0<=t<=self.duration:raise ValueError('Time outside trajectory')
        i=min(self.count-2,int(t/self.step));u=(t-i*self.step)/self.step;h=self.step
        a,b=self.states[i],self.states[i+1];p0,v0=a[:,:3],a[:,3:];p1,v1=b[:,:3],b[:,3:]
        p=(2*u**3-3*u*u+1)*p0+(u**3-2*u*u+u)*h*v0+(-2*u**3+3*u*u)*p1+(u**3-u*u)*h*v1
        v=(6*u*u-6*u)/h*p0+(3*u*u-4*u+1)*v0+(-6*u*u+6*u)/h*p1+(3*u*u-2*u)*v1
        return np.concatenate((p,v),axis=1)
