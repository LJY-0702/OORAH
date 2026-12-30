"""Validate shared orbital truth, all-camera monitoring and mask-gated clips."""
import argparse,json,math,sys
from pathlib import Path
import numpy as np
from PIL import Image
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from contracts.validate import validate,validate_sequence
from dynamics.orbital_elements import state_from_basis

def rows(path):return [json.loads(row) for row in path.read_text(encoding='utf-8').splitlines()]

def verify(output,elements_path):
    manifest=json.loads((output/'manifest.json').read_text(encoding='utf-8'));assert manifest['status']=='completed' and not manifest['pilot_only']
    scenario=json.loads((output/'scenario.json').read_text(encoding='utf-8'));world=rows(output/'worldstate.jsonl');monitor=rows(output/'camera-monitor.jsonl')
    validate(scenario,'event scenario');validate_sequence(world,scenario,'shared world');assert len(world)==len(monitor)==300
    assert len(scenario['observers'])==50 and len(scenario['objects'])==10 and manifest['world_propagations']==1
    ids={o['observer_id'] for o in scenario['observers']};target_ids={o['instance_id'] for o in scenario['objects']}
    elements=json.loads(elements_path.read_text(encoding='utf-8'));mu=elements['mu_m3_s2'];energy_error=0;position_error=0
    element_map={e['identity']:e for e in elements['bodies']}
    target_elements=[e for e in elements['bodies'] if e['role']=='unknown_target']
    assert len({(e['a_m'],e['e'],e['inclination_deg'],e['raan_deg']) for e in target_elements})==10
    assert len({round(e['orbital_speed_m_s'],4) for e in target_elements})==10
    assert len({round(e['raan_deg'],4) for e in elements['bodies'] if e['role']=='fleet'})==5
    fleet_speed=[];altitudes=[]
    for record,entry in zip(world,monitor):
        assert len(record['observers'])==50 and len(record['objects'])==10
        assert record['frame_index']==entry['frame_index'] and record['timestamp_s']==entry['timestamp_s']
        assert set(entry['checked_observer_ids'])==ids
        for obj in record['objects']+record['observers']:
            identity=obj.get('observer_id',obj.get('instance_id'));e=element_map[identity];state=obj['state'];r=math.hypot(*state['position_m']);v=math.hypot(*state['velocity_m_s'])
            expected=-mu/(2*e['a_m']);energy=v*v/2-mu/r;energy_error=max(energy_error,abs((energy-expected)/expected))
            mean=e['mean_anomaly_rad']+math.sqrt(mu/e['a_m']**3)*record['timestamp_s'];predicted,_=state_from_basis(e['a_m'],e['e'],mean,e['p_hat'],e['q_hat'],mu)
            position_error=max(position_error,math.dist(predicted,state['position_m']))
            if e['role']=='fleet':fleet_speed.append(v);altitudes.append(r-6378137)
    assert energy_error<1e-8 and position_error<.01
    assert min(altitudes)>549999 and max(altitudes)<550001
    saved=[];detected=set();entry_checks=[]
    for clip in manifest['clips']:
        folder=output/clip['clip_directory'];run=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        annotations=rows(folder/'annotations.jsonl');links=rows(folder/'capture-links.jsonl');detections=rows(folder/'detections.jsonl')
        first,last=clip['world_frame_range'];assert len(annotations)==len(links)==len(detections)==last-first+1
        assert run['native_session']['scene_initializations']==1 and run['native_session']['status']=='success'
        for local,(ann,link,detection) in enumerate(zip(annotations,links,detections)):
            global_index=first+local;record=world[global_index];validate(ann,f'annotation/{global_index}')
            assert ann['frame_index']==global_index and ann['timestamp_s']==record['timestamp_s']
            assert link['clip_frame_index']==local and link['frame_index']==global_index and link['snapshot_id']==f'frame-{global_index:06d}'
            assert detection['world_frame_index']==global_index
            observed=next(o['state'] for o in record['observers'] if o['observer_id']==clip['observer_id'])
            assert ann['truth']['observer_world_state']==observed
            truth={o['instance_id']:o['state'] for o in record['objects']}
            mask=np.asarray(Image.open(folder/ann['truth']['mask_file']).convert('RGB'))[:,:,0]
            rgb=np.asarray(Image.open(folder/ann['inputs']['rgb_file']).convert('RGB'))
            assert set(np.unique(mask)).issubset(set(range(11)))
            for target,test in zip(ann['truth']['targets'],detection['targets']):
                assert target['world_state']==truth[target['instance_id']]
                selected=mask==target['mask_value'];assert int(selected.sum())==target['visible_pixel_count']
                bright=int(np.count_nonzero(selected & (rgb.max(axis=2)>8)))
                assert test['bright_target_pixels']==bright
                if bright:detected.add(target['instance_id'])
        actual=[d['clip_frame_index'] for d in detections if d['detected']]
        if clip['video']:
            assert actual and run['encoder_started_before_frame']==actual[0]
            assert (output/clip['video']).is_file();saved.append(clip['observer_id'])
            events=rows(folder/'pipeline-events.jsonl');encoder=next(e for e in events if e['event']=='encoder_started')
            assert encoder['frame_index']==actual[0]
            video=json.loads((folder/'rendered'/clip['observer_id']/'manifest.json').read_text(encoding='utf-8'))['video']
            assert video['frame_count']==len(annotations) and video['decoded_timestamps_s']==[i/scenario['fps'] for i in range(len(annotations))]
            assert video['encoded_during_world_run'] is False and video['encoded_during_event_replay'] is True
            entry_checks.append(dict(observer_id=clip['observer_id'],world_frame_range=[first,last],first_detection_frame=first+actual[0],
                video_frames=len(annotations),visible_target_ids=clip['visible_target_ids'],detected_target_ids=clip['detected_target_ids']))
        else:assert not actual and not list(folder.rglob('*.mp4'))
    for observer in manifest['no_event_observer_ids']:
        assert not list((output/'events').glob(observer+'-*'))
    assert detected==target_ids,'This bounded demonstration must actually detect all ten independently orbiting targets'
    assert len(saved)==manifest['saved_video_count']
    return dict(evidence_label='project-validated',passed=True,world_frames=len(world),observer_count=50,unknown_target_count=10,
        camera_frame_checks=len(monitor)*50,independent_unknown_orbits=10,independent_unknown_speeds=10,
        fleet_altitude_range_m=[min(altitudes),max(altitudes)],fleet_speed_range_m_s=[min(fleet_speed),max(fleet_speed)],
        max_two_body_energy_relative_error=energy_error,max_analytic_orbit_position_error_m=position_error,
        saved_camera_ids=saved,no_video_camera_count=len(manifest['no_event_observer_ids']),detected_target_ids=sorted(detected),clips=entry_checks,
        scope='synthetic LEO optical event workflow; truth/mask/brightness trigger, not real Starlink TLEs or calibrated Stargaze hardware; batch event rendering')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);p.add_argument('--elements',type=Path,required=True);p.add_argument('--report',type=Path,required=True)
    a=p.parse_args();report=verify(a.output,a.elements);a.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8');print(json.dumps(report))
