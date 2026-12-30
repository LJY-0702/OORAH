"""Deterministic camera boundary checks, including occlusion and truncated runs."""
import json
from pathlib import Path
import sys
import tempfile
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from replay.event_recorder import EventRecorder


class FrameSink:
    def __init__(self,*args):self.frames=[]
    def write(self,path):self.frames.append(path)
    def finish(self):return dict(file='preview.mp4',frame_count=len(self.frames))
    def abort(self):pass


def check():
    checks={}
    with tempfile.TemporaryDirectory(dir=ROOT/'outputs',prefix='boundary-check-') as temporary:
        base=Path(temporary)
        def simulate(name, visible, geometry, count=100, fps=30):
            recorder=EventRecorder(base/name,None,fps,32,32,encoder_factory=FrameSink,materialize=False)
            for index in range(count):
                recorder.push(dict(world_frame_index=index,timestamp_s=index/fps,rgb=f'{index}.png'),
                    visible.get(index,[]),geometry.get(index,[]))
            return recorder.finish()
        visible={i:['dark-target'] for i in list(range(30,35))+list(range(45,51))}
        geometry={i:['dark-target'] for i in range(30,51)}
        episodes=simulate('occlusion',visible,geometry)
        assert len(episodes)==1
        event=episodes[0]
        assert [x['world_frame_index'] for x in event['frames']]==list(range(15,67))
        assert event['boundary_complete'] and event['last_visible_world_frame']==50
        checks['dark_target_occlusion_and_half_second_padding']=True
        assert simulate('empty',{},geometry)==[]
        checks['geometry_cannot_start_recording']=True
        visible={30:['a'],45:['b'],80:['c']}
        episodes=simulate('return_and_new_event',visible,visible,count=110)
        assert len(episodes)==2
        assert episodes[0]['target_ids']==['a','b']
        assert episodes[0]['frames'][-1]['world_frame_index']==61
        assert episodes[1]['frames'][0]['world_frame_index']==65
        checks['return_during_postroll_and_separate_event']=True
        episodes=simulate('truncated',{0:['a'],99:['a']},{0:['a'],99:['a']})
        assert episodes[0]['start_truncated'] and not episodes[0]['boundary_complete']
        assert episodes[-1]['end_truncated'] and not episodes[-1]['boundary_complete']
        checks['simulation_edges_never_claim_complete_events']=True
        recorder=EventRecorder(base/'gap',None,30,32,32,encoder_factory=FrameSink,materialize=False)
        recorder.push(dict(world_frame_index=0,timestamp_s=0,rgb='0.png'),['a'],['a'])
        try:recorder.push(dict(world_frame_index=2,timestamp_s=2/30,rgb='2.png'),[],[])
        except ValueError:checks['missing_frame_rejected']=True
        else:raise AssertionError('Missing frame accepted')
    report=dict(status='passed',evidence_kind='project-validated',scope='boundary state machine; synthetic frame sink, not Unreal/encoder/month coverage',checks=checks)
    destination=ROOT/'docs/validation/event-boundaries.json'
    destination.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report))


if __name__=='__main__':check()
