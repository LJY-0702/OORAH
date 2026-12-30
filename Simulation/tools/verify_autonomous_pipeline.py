"""Validate native quiet throughput, writer independence and GMAT interpolation."""
import argparse
import json
from pathlib import Path
import sys
import numpy as np
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.trajectory import Trajectory
from adapter.geometry import camera_pose
from adapter.live_world import atomic_json
from contracts.validate import read
from dynamics.gmat_orbits import GmatOrbits


def verify(idle,events,scenario,report_path):
    idle=Path(idle).resolve();events=Path(events).resolve();scenario=read(scenario)
    quiet=read(idle/'manifest.json');recording=read(events/'manifest.json')
    assert quiet['status']==recording['status']=='completed'
    native=quiet['native_session']
    assert quiet['observers']==50
    assert quiet['population']==500 and native['captures']==0
    assert native['capture_inactive_simulation_s']>=30 and native['capture_inactive_speed_x']>1
    assert recording['captures_pending_when_native_finished']>0
    assert recording['consumer_drained_at_wall_s']>recording['native_finished_at_wall_s']
    observations=[json.loads(line) for line in (events/'pipeline-observations.jsonl').read_text().splitlines()]
    behind=[o for o in observations if o['native_alive'] and o['native_captures']>o['consumed_captures']+10]
    assert len(behind)>=2 and behind[-1]['world_elapsed_s']>behind[0]['world_elapsed_s']
    camera_errors=[];complete=[]
    definitions={o['observer_id']:o for o in scenario['observers']}
    for event in read(events/'capture/manifest.json')['events']:
        if event['boundary_complete']:complete.append(event['directory'])
        with (Path(event['directory'])/'annotations.jsonl').open() as source:
            for line in source:
                annotation=json.loads(line);definition=definitions[annotation['observer_id']]
                _,expected=camera_pose(annotation['truth']['observer_world_state'],definition['camera'],definition['initial_state'],{})
                a=np.asarray(expected['T_camera_from_world_m']);b=np.asarray(annotation['truth']['camera']['T_camera_from_world_m'])
                camera_errors.append((float(np.max(np.abs(a[:3,:3]-b[:3,:3]))),float(np.max(np.abs(a[:3,3]-b[:3,3])))))
    assert complete and camera_errors and max(e[0] for e in camera_errors)<1e-6 and max(e[1] for e in camera_errors)<.01
    trajectory=Trajectory(events/'native/trajectory.bin');entries=scenario['objects']+scenario['observers']
    gmat=GmatOrbits([('body',i,e['initial_state'],None) for i,e in enumerate(entries)],scenario['epoch_utc'],scenario['dynamics']['gravity_mu_m3_s2'])
    errors=[]
    for t in np.arange(.5,trajectory.duration,.5):
        reference=np.asarray(gmat.step(float(t)-gmat.time));sample=trajectory.at(float(t))[:len(entries)]
        errors.append((float(np.linalg.norm(reference[:,:3]-sample[:,:3],axis=1).max()),float(np.linalg.norm(reference[:,3:]-sample[:,3:],axis=1).max())))
    assert max(e[0] for e in errors)<.0001 and max(e[1] for e in errors)<.0001
    report=dict(evidence_kind='project-validated',passed=True,scope=f"controlled {quiet['requested_duration_s']:g}-second no-capture native throughput, {recording['requested_duration_s']:g}-second production scene with consumer backlog, sampled GMAT half-second reference and camera transforms; not full five-day recall",
        idle_source=str(idle),event_source=str(events),capture_inactive_speed_x=native['capture_inactive_speed_x'],
        captures_pending_when_native_finished=recording['captures_pending_when_native_finished'],
        world_advanced_while_consumer_behind_s=behind[-1]['world_elapsed_s']-behind[0]['world_elapsed_s'],
        complete_events=complete,maximum_camera_rotation_matrix_error=max(e[0] for e in camera_errors),maximum_camera_translation_error_m=max(e[1] for e in camera_errors),
        idle_prepared_inputs_excluded=quiet['timing'].get('prepared_inputs_excluded',False),
        maximum_hermite_position_error_m=max(e[0] for e in errors),maximum_hermite_velocity_error_m_s=max(e[1] for e in errors))
    atomic_json(report_path,report);print(json.dumps(report))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--idle',type=Path,required=True);p.add_argument('--events',type=Path,required=True);p.add_argument('--scenario',type=Path,required=True);p.add_argument('--report',type=Path,required=True)
    a=p.parse_args();verify(a.idle,a.events,a.scenario,a.report)
