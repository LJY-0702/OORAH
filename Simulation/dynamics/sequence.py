"""Scenario → fixed-index WorldState; no rendering or tracking dependencies."""
import copy
from contracts.validate import ContractError, read, validate
from dynamics.physics import attitude_step, inertia_solver, orbit_step

IDENTITY_INERTIA = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]


def propagate(scenario, scenario_path, version):
    return list(iter_propagate(scenario, scenario_path, version))


def iter_propagate(scenario, scenario_path, version):
    """Advance only when consumed; identical fixed-index truth to batch propagation."""
    settings = scenario['dynamics']
    if settings['mode'] != 'two_body_torque_free':
        raise ContractError('dynamics/mode', 'Worker propagates two_body_torque_free only; calibration consumes given samples')
    count = round(scenario['duration_s']*scenario['fps'])
    if count > 36000:
        raise ContractError('duration_s,fps', 'Current worker limit is 36000 frames per sequence')
    models = {item['model_id']: read(scenario_path.parent/item['manifest']) for item in scenario['model_packages']}
    bodies = []
    for item in scenario['objects']:
        bodies.append(('object', item['instance_id'], copy.deepcopy(item['initial_state']), models[item['model_id']]['inertia_kg_m2']))
    for item in scenario['observers']:
        if any(item['initial_state']['angular_velocity_body_rad_s']) and 'observer_attitude_constant_body_rate' not in settings['approximations']:
            raise ContractError('dynamics/approximations', 'Nonzero observer spin requires observer_attitude_constant_body_rate; observer inertia is not configured')
        bodies.append(('observer', item['observer_id'], copy.deepcopy(item['initial_state']), IDENTITY_INERTIA))
    solvers = [inertia_solver(item[3]) for item in bodies]
    for kind, identity, state, _ in bodies:
        if not any(state['position_m']):
            raise ContractError(f'{kind}/{identity}/initial_state/position_m', 'Point-mass gravity is undefined at Earth origin')
    step = 1/(scenario['fps']*settings['physics_steps_per_frame'])
    gmat_backend = None
    if settings['integrator'] == 'GMAT_PrinceDormand78':
        from dynamics.gmat_orbits import GmatOrbits
        try:
            gmat_backend = GmatOrbits(bodies, scenario['epoch_utc'], settings['gravity_mu_m3_s2'])
        except Exception as error:
            raise ContractError('dynamics/GMAT', f'{error}; run Setup-Gmat.ps1; no RK4 fallback') from error
    for index in range(count):
        record = dict(contract='bastion.worldstate', schema_version=1, scenario_id=scenario['scenario_id'],
                      epoch_utc=scenario['epoch_utc'], frame_index=index, timestamp_s=index/scenario['fps'],
                      fps=scenario['fps'], world_frame='GCRF', dynamics=copy.deepcopy(settings),
                      producer=dict(name='bastion-gmat-R2026a' if gmat_backend else 'bastion-stdlib-worker', version=version, evidence_kind='simulated'),
                      objects=[], observers=[])
        for kind, identity, state, _ in bodies:
            if kind == 'object':
                record['objects'].append(dict(instance_id=identity, exists=True, state=copy.deepcopy(state)))
            else:
                record['observers'].append(dict(observer_id=identity, state=copy.deepcopy(state)))
        validate(record, f'worldstate/frame={index}')
        yield record
        if index == count-1:
            break
        for _ in range(settings['physics_steps_per_frame']):
            try:
                translations = gmat_backend.step(step) if gmat_backend else None
            except Exception as error:
                raise ContractError(f'dynamics/GMAT/frame={index+1}', str(error)) from error
            for body_index, (kind, identity, state, inertia) in enumerate(bodies):
                try:
                    translation = translations[body_index] if translations is not None else orbit_step(state['position_m']+state['velocity_m_s'], step, settings['gravity_mu_m3_s2'])
                    rotation = attitude_step(state['quaternion_body_to_world_xyzw']+state['angular_velocity_body_rad_s'], step, inertia, solvers[body_index])
                except (ValueError, OverflowError, ZeroDivisionError) as error:
                    raise ContractError(f'{kind}/{identity}/frame={index+1}', str(error)) from error
                state.update(position_m=translation[:3], velocity_m_s=translation[3:],
                             quaternion_body_to_world_xyzw=rotation[:4], angular_velocity_body_rad_s=rotation[4:])
