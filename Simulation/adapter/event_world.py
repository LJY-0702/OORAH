"""50 shared-world camera monitors; persist video only after an actual ID mask hit.

This first event workflow propagates one common world, scans geometric camera
visibility, then persistently renders candidate episodes from immutable truth.
It is a batch event recorder, not a realtime GUI or an image-based detector.
"""
import argparse,hashlib,json,math,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from contracts.validate import read,validate
from dynamics.sequence import iter_propagate
from dynamics.worker import VERSION
from adapter.geometry import camera_pose
from adapter.live_world import atomic_json,run as render_clip

def candidates(record,scenario,models,min_pixels=2):
    targets={o['instance_id']:o['state'] for o in record['objects']};states={s['observer_id']:s['state'] for s in record['observers']}
    found={}
    for definition in scenario['observers']:
        observer=states[definition['observer_id']]
        _,camera=camera_pose(observer,definition['camera'],definition['initial_state'],targets)
        T=camera['T_camera_from_world_m'];f=camera['K'][0][0];w,h=camera['width'],camera['height'];hits=[]
        for obj in scenario['objects']:
            p=targets[obj['instance_id']]['position_m'];cv=[sum(T[i][j]*p[j] for j in range(3))+T[i][3] for i in range(3)]
            radius=math.hypot(*models[obj['model_id']]['dimensions_m'])/2
            if cv[2]<=radius:continue
            projected=f*radius/(cv[2]-radius)
            if projected*2<min_pixels:continue
            u,v=f*cv[0]/cv[2]+w/2,f*cv[1]/cv[2]+h/2
            if u+projected<0 or u-projected>=w or v+projected<0 or v-projected>=h:continue
            # Reject lines intersecting a conservative spherical Earth before
            # the target. Actual mesh occlusion is checked by Unreal ID masks.
            origin=observer['position_m'];d=[p[i]-origin[i] for i in range(3)];dd=sum(x*x for x in d)
            fraction=-sum(origin[i]*d[i] for i in range(3))/dd
            if 0<fraction<1 and math.hypot(*[origin[i]+fraction*d[i] for i in range(3)])<6356752:continue
            hits.append(obj['instance_id'])
        if hits:found[definition['observer_id']]=hits
    return found

def intervals(indices,count,pad=6,gap=15):
    if not indices:return []
    groups=[];start=previous=indices[0]
    for index in indices[1:]:
        if index-previous>gap:groups.append([max(0,start-pad),min(count-1,previous+pad)]);start=index
        previous=index
    groups.append([max(0,start-pad),min(count-1,previous+pad)])
    merged=[]
    for first,last in groups:
        if merged and first<=merged[-1][1]+1:merged[-1][1]=max(last,merged[-1][1])
        else:merged.append([first,last])
    return merged

def run(scenario_path,runtime,ffmpeg,output,pilot=False,image_detector=True):
    scenario_path=Path(scenario_path).resolve();output=Path(output).resolve();started=time.monotonic()
    scenario=read(scenario_path);validate(scenario,scenario_path,scenario_path.parent,True)
    if not 0<scenario['duration_s']<=10:raise ValueError('This accepted event slice is bounded to 10 simulated seconds; longer sky geometry is a later iteration')
    output.mkdir(parents=True,exist_ok=False)
    models={m['model_id']:read(scenario_path.parent/m['manifest']) for m in scenario['model_packages']}
    report=dict(status='monitoring',scenario_id=scenario['scenario_id'],observer_count=len(scenario['observers']),target_count=len(scenario['objects']),
        expected_world_frames=round(scenario['duration_s']*scenario['fps']),monitor_mode='shared truth pinhole geometry then Unreal mask confirmation',
        min_projected_diameter_px=2,trigger_rule='at least one target ID pixel with max RGB > 8; uncalibrated synthetic visibility test',world_propagations=1,clips=[],pilot_only=pilot,
        runtime_sha256=hashlib.sha256(Path(runtime).read_bytes()).hexdigest())
    report['scenario_source']=str(scenario_path)
    if image_detector:report['trigger_rule']='RGB minus ideal synthetic known-background; area>=6 and channel residual>20; mask/target truth evaluation only'
    report['scenario_sha256']=hashlib.sha256(scenario_path.read_bytes()).hexdigest()
    atomic_json(output/'id-map.json',{str(i+1):o['instance_id'] for i,o in enumerate(scenario['objects'])})
    copied=json.loads(json.dumps(scenario))
    for m in copied['model_packages']:m['manifest']=str((scenario_path.parent/m['manifest']).resolve())
    for field in ['earth_manifest','starfield_manifest','moon_manifest']:
        if field in copied.get('environment',{}):copied['environment'][field]=str((scenario_path.parent/copied['environment'][field]).resolve())
    atomic_json(output/'scenario.json',copied)
    atomic_json(output/'manifest.json',report)
    records=[];monitor=[];indices={o['observer_id']:[] for o in scenario['observers']}
    try:
        with (output/'worldstate.jsonl').open('w',encoding='utf-8') as world,(output/'camera-monitor.jsonl').open('w',encoding='utf-8') as events:
            for record in iter_propagate(scenario,scenario_path,VERSION):
                seen=candidates(record,scenario,models);records.append(record)
                world.write(json.dumps(record)+'\n')
                entry=dict(frame_index=record['frame_index'],timestamp_s=record['timestamp_s'],checked_observer_ids=list(indices),candidate_targets=seen)
                events.write(json.dumps(entry)+'\n');monitor.append(entry)
                for observer in seen:indices[observer].append(record['frame_index'])
        plan=[dict(observer_id=observer,world_frame_range=span) for observer,frames in indices.items() for span in intervals(frames,len(records))]
        atomic_json(output/'event-plan.json',dict(observer_count=len(indices),episodes=plan,all_camera_checks=len(indices)*len(records)))
        report.update(status='rendering',world_frames=len(records),candidate_episode_count=len(plan),monitored_camera_frames=len(indices)*len(records))
        atomic_json(output/'manifest.json',report)
        for number,event in enumerate(plan[:1] if pilot else plan):
            first,last=event['world_frame_range']
            if pilot:last=min(last,first+59);event=dict(event,world_frame_range=[first,last])
            destination=output/'events'/f"{event['observer_id']}-event-{number+1:03d}"
            result=render_clip(scenario_path,runtime,ffmpeg,destination,event['observer_id'],timeout=900,
                startup_min_lit_target_pixels=0,shared_records=records[first:last+1],save_only_if_visible=True,image_detector=image_detector)
            annotations=[json.loads(row) for row in (destination/'annotations.jsonl').read_text(encoding='utf-8').splitlines()]
            visible={t['instance_id'] for a in annotations for t in a['truth']['targets'] if t['visible_pixel_count']>0}
            detections=[json.loads(row) for row in (destination/'detections.jsonl').read_text(encoding='utf-8').splitlines()]
            detected={t['instance_id'] for d in detections for t in d['targets'] if t['bright_target_pixels']>0}
            entry=dict(**event,status='saved' if result['video'] else 'rejected_no_visible_pixels',visible_target_ids=sorted(visible),
                detected_target_ids=sorted(detected),first_detection_world_frame=next((d['world_frame_index'] for d in detections if d['detected']),None),
                clip_directory=str(destination.relative_to(output)),video=str((destination/result['video']).relative_to(output)) if result['video'] else None,
                native_scene_initializations=result['native_session']['scene_initializations'])
            report['clips'].append(entry);atomic_json(output/'manifest.json',report)
            print(json.dumps(entry),flush=True)
        report.update(status='pilot_completed' if pilot else 'completed',saved_video_count=sum(c['video'] is not None for c in report['clips']),
            no_event_observer_ids=[o for o,frames in indices.items() if not frames],elapsed_wall_s=round(time.monotonic()-started,3))
        atomic_json(output/'manifest.json',report);return report
    except Exception as error:
        report.update(status='failed',error=str(error));atomic_json(output/'manifest.json',report);raise

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--scenario',type=Path,required=True);p.add_argument('--runtime',type=Path,required=True);p.add_argument('--ffmpeg',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--pilot',action='store_true')
    a=p.parse_args();print(json.dumps(run(a.scenario,a.runtime,a.ffmpeg,a.output,a.pilot)))
