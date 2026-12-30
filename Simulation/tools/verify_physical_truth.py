"""M08–M10 acceptance card from PHYSICAL_TRUTH.md; independent analytic references."""
import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dynamics.physics import orbit_step, attitude_step, inertia_solver
from contracts.validate import validate_sequence


def norm(values):
    return math.sqrt(sum(value*value for value in values))


def matrix(q):
    x, y, z, w = q
    return [[1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
            [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
            [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]]


def matvec(a, v):
    return [sum(a[i][j]*v[j] for j in range(3)) for i in range(3)]


def dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def rodrigues(omega, time_s):
    rate = norm(omega)
    if rate == 0:
        return [[1,0,0],[0,1,0],[0,0,1]]
    u = [value/rate for value in omega]
    c, s = math.cos(rate*time_s), math.sin(rate*time_s)
    skew = [[0,-u[2],u[1]],[u[2],0,-u[0]],[-u[1],u[0],0]]
    return [[c*(i==j)+(1-c)*u[i]*u[j]+s*skew[i][j] for j in range(3)] for i in range(3)]


def orbit_case(inclined):
    mu, period = 398600441800000.0, 6000
    radius = (mu*(period/(2*math.pi))**2)**(1/3)
    speed = math.sqrt(mu/radius)
    a = [1,0,0] if not inclined else [math.sqrt(0.5),math.sqrt(0.5),0]
    b = [0,1,0] if not inclined else [-0.5,0.5,math.sqrt(0.5)]
    state = [radius*x for x in a]+[speed*x for x in b]
    max_position = max_velocity = 0
    for step in range(1, period+1):
        state = orbit_step(state, 1.0, mu)
        phase = math.sqrt(mu/radius**3)*step
        expected = [radius*(math.cos(phase)*a[i]+math.sin(phase)*b[i]) for i in range(3)]
        velocity = [speed*(-math.sin(phase)*a[i]+math.cos(phase)*b[i]) for i in range(3)]
        position_error = norm([state[i]-expected[i] for i in range(3)])
        max_position = max(max_position, position_error)
        max_velocity = max(max_velocity, norm([state[i+3]-velocity[i] for i in range(3)]))
    assert max_position <= 0.01, max_position
    return dict(inclined=inclined, radius_m=radius, duration_s=period, step_s=1,
                max_position_error_m=max_position, final_position_error_m=position_error,
                max_velocity_error_m_s=max_velocity, position_limit_m=0.01)


def rotation_case(inertia, omega, duration, analytic):
    q0 = [0, math.sin(0.3), 0, math.cos(0.3)]
    initial_matrix = matrix(q0)
    state = q0+omega
    solver = inertia_solver(inertia)
    energy0 = dot(omega, matvec(inertia, omega))/2
    momentum0 = matvec(initial_matrix, matvec(inertia, omega))
    angle = qerror = energy = momentum = 0.0
    for step in range(1, duration*120+1):
        state = attitude_step(state, 1/120, inertia, solver)
        qerror = max(qerror, abs(norm(state[:4])-1))
        r = matrix(state[:4])
        if analytic:
            expected_delta = rodrigues(omega, step/120)
            expected = [[sum(initial_matrix[i][k]*expected_delta[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
            frobenius = norm([r[i][j]-expected[i][j] for i in range(3) for j in range(3)])
            angle = max(angle, 2*math.asin(min(1, frobenius/math.sqrt(8))))
        current_energy = dot(state[4:], matvec(inertia, state[4:]))/2
        current_momentum = matvec(r, matvec(inertia, state[4:]))
        energy = max(energy, abs(current_energy-energy0)/energy0 if energy0 else abs(current_energy))
        momentum = max(momentum, norm([a-b for a,b in zip(current_momentum,momentum0)])/norm(momentum0) if norm(momentum0) else norm(current_momentum))
    assert qerror <= 1e-12 and energy <= 1e-8 and momentum <= 1e-8, (qerror,energy,momentum)
    if analytic:
        assert angle <= 1e-8, angle
    return dict(inertia_kg_m2=inertia, initial_omega_rad_s=omega, duration_s=duration, step_s=1/120,
                analytic=analytic, max_angle_error_rad=angle if analytic else None,
                max_quaternion_norm_error=qerror, relative_energy_drift=energy,
                relative_world_momentum_drift=momentum,
                limits=dict(angle_rad=1e-8, quaternion_norm=1e-12, relative_conservation=1e-8))


def worker_case(bundle, destination, original_bundle):
    destination.mkdir(exist_ok=False, parents=True)
    scenario_path = bundle/'contracts/examples/physical-sequence.json'
    scenario = json.loads(scenario_path.read_text(encoding='utf-8-sig'))
    environment = dict(os.environ, PATH='', PYTHONHOME='Z:/missing', PYTHONPATH='Z:/missing')
    command = [str(bundle/'runtime/python.exe'), '-B', str(bundle/'dynamics/worker.py')]
    def run(arguments, expected):
        result = subprocess.run(command+list(map(str, arguments)), cwd=destination, env=environment,
                                capture_output=True, text=True, encoding='utf-8', timeout=120)
        assert result.returncode == expected, (result.returncode, result.stderr)
        return json.loads(result.stdout if expected==0 else result.stderr)
    outputs = [destination/'first.jsonl', destination/'repeat.jsonl']
    for output in outputs:
        response = run(['--generate','--scenario',scenario_path,'--output',output], 0)
        assert response['records']==300 and response['propagated']
    blob = outputs[0].read_bytes()
    assert blob == outputs[1].read_bytes()
    records = [json.loads(line) for line in blob.splitlines()]
    validate_sequence(records, scenario)
    assert len(records)==300 and records[-1]['timestamp_s']==299/30
    assert all(record['producer']['evidence_kind']=='simulated' for record in records)
    assert records[-1]['objects'][0]['state']['position_m'] != records[0]['objects'][0]['state']['position_m']
    assert records[-1]['objects'][0]['state']['quaternion_body_to_world_xyzw'] != records[0]['objects'][0]['state']['quaternion_body_to_world_xyzw']
    integrated_position_error = integrated_angle_error = 0
    for record in records:
        t = record['timestamp_s']
        phase = math.sqrt(scenario['dynamics']['gravity_mu_m3_s2']/7000000**3)*t
        expected_position = [7000000*math.cos(phase),7000000*math.sin(phase),0]
        state = record['objects'][0]['state']
        integrated_position_error = max(integrated_position_error,norm([a-b for a,b in zip(state['position_m'],expected_position)]))
        expected_rotation = rodrigues([.3,.4,.5],t)
        actual_rotation = matrix(state['quaternion_body_to_world_xyzw'])
        error = norm([actual_rotation[i][j]-expected_rotation[i][j] for i in range(3) for j in range(3)])
        integrated_angle_error = max(integrated_angle_error,2*math.asin(min(1,error/math.sqrt(8))))
    assert integrated_position_error <= 0.01 and integrated_angle_error <= 1e-8
    run(['--generate','--scenario',scenario_path,'--output',outputs[0]],2)
    assert outputs[0].read_bytes()==blob
    rejected = []
    for name in ['singular_gravity','calibration_mode','missing_model','unmarked_observer_spin','invalid_inertia','nonobject_document']:
        broken = copy.deepcopy(scenario)
        # Keep valid model paths when moving a scenario outside its examples directory.
        for item in broken['model_packages']:
            item['manifest'] = os.path.relpath(scenario_path.parent/item['manifest'], destination)
        if name=='singular_gravity': broken['objects'][0]['initial_state']['position_m']=[0,0,0]
        if name=='calibration_mode': broken['dynamics'].update(mode='kinematic_calibration',integrator='given_samples')
        if name=='missing_model': broken['model_packages'][0]['manifest']='missing/model.json'
        if name=='unmarked_observer_spin': broken['dynamics']['approximations'].remove('observer_attitude_constant_body_rate')
        if name=='invalid_inertia':
            package = json.loads((bundle/'model-packages/contract-cube/model.json').read_text(encoding='utf-8-sig'))
            package['inertia_kg_m2'][0][0]=-1
            bad_model = destination/'invalid-model.json'
            bad_model.write_text(json.dumps(package),encoding='utf-8')
            broken['model_packages'][0]['manifest']=bad_model.name
        bad_scenario = destination/(name+'.json')
        bad_output = destination/(name+'.jsonl')
        bad_scenario.write_text(json.dumps([] if name=='nonobject_document' else broken), encoding='utf-8')
        error = run(['--generate','--scenario',bad_scenario,'--output',bad_output],2)
        assert not bad_output.exists() and all(key in error for key in ['location','cause','fix'])
        rejected.append(dict(case=name, code=error['code'], location=error['location'].replace(str(destination),'{output}')))
    command = [str(original_bundle/'runtime/python.exe'), '-B', str(original_bundle/'dynamics/worker.py')]
    original_output = destination/'original-location.jsonl'
    run(['--generate','--scenario',original_bundle/'contracts/examples/physical-sequence.json','--output',original_output],0)
    assert original_output.read_bytes()==blob
    return dict(records=len(records), observers=len(scenario['observers']), first_time_s=0,
                last_time_s=records[-1]['timestamp_s'], physics_step_s=1/120,
                reproducible_bytes=True, relocated_bytes_match=True, sha256=hashlib.sha256(blob).hexdigest(),
                analytic_position_max_error_m=integrated_position_error,
                analytic_rotation_max_error_rad=integrated_angle_error,
                overwrite_preserved=True, rejected_cases=rejected)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle',type=Path,required=True)
    parser.add_argument('--original-bundle',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    start=time.perf_counter()
    source_hashes = {}
    for name in ['physics.py','sequence.py','worker.py']:
        source = (ROOT/'dynamics'/name).read_bytes()
        assert source == (args.bundle/'dynamics'/name).read_bytes(), f'Bundle/source mismatch: {name}'
        assert source == (args.original_bundle/'dynamics'/name).read_bytes(), f'Original/source mismatch: {name}'
        source_hashes[name] = hashlib.sha256(source).hexdigest()
    report=dict(status='passed', evidence_label='project-validated',
                source_sha256=source_hashes,
                criteria='Simulation/docs/archive/PHYSICAL_TRUTH.md acceptance card, fixed before execution',
                orbit=[orbit_case(False),orbit_case(True)],
                rotation=[rotation_case([[2,0,0],[0,2,0],[0,0,2]],[0.3,-0.4,0.5],10,True),
                          rotation_case([[2,0,0],[0,3,0],[0,0,4]],[0,0,0.7],10,True),
                          rotation_case([[2,0,0],[0,2,0],[0,0,2]],[0,0,0],10,True),
                          rotation_case([[2,.2,.1],[.2,3,.3],[.1,.3,4]],[.3,-.4,.5],60,False)],
                worker=worker_case(args.bundle.resolve(),args.output.resolve(),args.original_bundle.resolve()))
    report['elapsed_seconds']=time.perf_counter()-start
    args.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(status='passed', orbit_max_error_m=max(item['max_position_error_m'] for item in report['orbit']),
                         rotation_max_angle_rad=max(item['max_angle_error_rad'] or 0 for item in report['rotation']),
                         records=report['worker']['records'],report=str(args.report))))
