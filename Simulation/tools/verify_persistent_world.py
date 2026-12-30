"""Verify shared-clock data, actual persistent object IDs and progressive production."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from contracts.validate import validate
from adapter.solar_system import validate_snapshot
from verify_runtime_pixels import read_png


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]


def verify(output):
    manifest = json.loads((output/'manifest.json').read_text(encoding='utf-8'))
    assert manifest['status']=='completed'
    count, fps = manifest['expected_frames'], manifest['fps']
    assert manifest['completed_frames']==count and count==round(10*fps), 'Full P2 acceptance is 10 seconds'
    world, solar, nav, observed, links = [lines(output/name) for name in
        ('worldstate.jsonl','celestial-snapshots.jsonl','global-navigation.jsonl','annotations.jsonl','capture-links.jsonl')]
    assert all(len(data)==count for data in (world,solar,nav,observed,links))
    rendered = output/'rendered'/manifest['observer_id']
    native = manifest['native_session']
    assert native['status']=='success' and native['completed_frames']==count and native['scene_initializations']==1
    persistent_keys = ['scene_actor_ids','rgb_capture_actor_id','mask_capture_actor_id','rgb_render_target_id','mask_render_target_id']
    initial_ids = None
    background_roles = set()
    for index in range(count):
        validate(world[index],f'world/{index}')
        validate_snapshot(solar[index])
        validate(observed[index],f'observation/{index}')
        expected_id = f'frame-{index:06d}'
        assert nav[index]['snapshot_id']==solar[index]['snapshot_id']==links[index]['snapshot_id']==expected_id
        assert world[index]['frame_index']==observed[index]['frame_index']==solar[index]['frame_index']==links[index]['frame_index']==index
        assert world[index]['timestamp_s']==observed[index]['timestamp_s']==solar[index]['elapsed_s']==links[index]['timestamp_s']==index/fps
        frame_manifest = json.loads((rendered/links[index]['frame']['manifest']).read_text(encoding='utf-8'))
        assert frame_manifest['status']=='success' and frame_manifest['mask_palette_exact']
        assert frame_manifest['snapshot_id']==expected_id and frame_manifest['timestamp_s']==index/fps
        assert frame_manifest['scene_initializations']==1 and frame_manifest['capture_actor_initializations']==2 and frame_manifest['render_target_initializations']==2
        assert frame_manifest['pbr_materials_replaced_for_mask'] is False
        ids = {key:frame_manifest[key] for key in persistent_keys}
        if initial_ids is None:
            initial_ids = ids
        assert ids == initial_ids, 'Actor or render target was recreated'
        assert all(p['mesh_cache_reused'] is False for p in frame_manifest['packages']), 'Packages should only be loaded once, not per frame'
        assert {p['package_id'] for p in frame_manifest['packages']}=={
            'nasa-landsat7','wgs84-viirs-earth','hipparcos-apparent-stars','physical-moon','nominal-solar-disc'}
        for field in ('rgb','instance_mask'):
            path = rendered/links[index]['frame'][field]
            assert path.is_file()
        if index:
            assert (rendered/'queue'/f'{index:06d}.json').stat().st_mtime_ns >= (rendered/'ack'/f'{index-1:06d}.json').stat().st_mtime_ns
        earth = next(b for b in solar[index]['bodies'] if b['body_id']=='earth')
        for entry in nav[index]['observers']:
            local = next(o['state'] for o in world[index]['observers'] if o['observer_id']==entry['observer_id'])
            assert entry['position_m']==[a+b for a,b in zip(earth['position_m'],local['position_m'])]
            assert entry['velocity_m_s']==[a+b for a,b in zip(earth['velocity_m_s'],local['velocity_m_s'])]
    events = lines(output/'pipeline-events.jsonl')
    assert events[0]['event']=='encoder_started'
    event_map = {(e['event'],e['frame_index']):e['wall_elapsed_s'] for e in events}
    for index in range(count):
        assert event_map['state_produced',index] <= event_map['frame_captured',index] <= event_map['video_frame_written',index]
        if index:
            assert event_map['video_frame_written',index-1] <= event_map['state_produced',index]
    assert event_map['video_frame_written',0] < event_map['state_produced',count-1]
    replay = json.loads((rendered/'manifest.json').read_text(encoding='utf-8'))
    video = replay['video']
    assert video['frame_count']==count and video['decoded_dimensions']==[1024,1024] and video['encoded_during_world_run']
    assert video['sha256']==hashlib.sha256((rendered/video['file']).read_bytes()).hexdigest()
    assert video['decoded_timestamps_s']==[i/fps for i in range(count)]
    scenario = json.loads((output/'scenario.json').read_text(encoding='utf-8'))
    assert scenario['observers'][0]['camera']['pointing']['mode']=='body_fixed', 'Accepted demo camera must be attached to the observer'
    assert manifest['max_persistent_star_error_px'] <= 1
    visual = []
    for index in (0,count//2,count-1):
        frame = links[index]['frame']
        width,height,rgb = read_png(rendered/frame['rgb'])
        _,_,mask = read_png(rendered/frame['instance_mask'])
        target = [i for i,pixel in enumerate(mask) if pixel[0]==1]
        assert target and any(max(rgb[i])>4 for i in target), 'Target is missing or wholly black'
        # Daylit Earth remains present outside the target silhouette.
        background = sum(max(pixel)>30 for i,pixel in enumerate(rgb) if mask[i][0]==0)
        assert background>10000, 'M2X background was lost'
        visual.append(dict(frame_index=index,target_pixels=len(target),background_nonblack_pixels=background,
                           rgb_path=str((rendered/frame['rgb']).resolve())))
    return dict(evidence_label='project-validated',passed=True,frame_count=count,fps=fps,
        video_dimensions=[1024,1024],video_duration_s=count/fps,
        scene_initializations=1,actual_persistent_ids=initial_ids,
        no_pbr_material_replacement=True,one_frame_backpressure=True,
        first_video_frame_before_last_state=True,body_fixed_observer_camera=True,
        max_persistent_star_projection_error_px=manifest['max_persistent_star_error_px'],
        checked_visual_frames=visual,runtime_sha256=manifest['runtime_sha256'],
        scope='P1/P2 bounded Earth-neighborhood run; does not accept P3 physical lighting, planetary orientations, eight-planet visuals, GUI or 50 observers')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    report=verify(args.output.resolve())
    args.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report))
