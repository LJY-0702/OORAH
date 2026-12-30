"""T01 checks: configurable +-5 frame event window, per-frame measurement table, provenance, progress bar."""
import json
from pathlib import Path
import sys
import tempfile
import numpy as np
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from replay.event_recorder import EventRecorder
from adapter.measurements import frame_rows,MeasurementWriter,read_measurements,reconstruct_events
from adapter.provenance import sha256_file,git_state,require_clean,progress_line


class Sink:
    def __init__(self,*args):self.n=0
    def write(self,path):self.n+=1
    def finish(self):return dict(file='preview.mp4',frame_count=self.n)
    def abort(self):pass


def events(base,visible,count=100,fps=30,pad=5):
    recorder=EventRecorder(base,None,fps,8,8,padding_frames=pad,encoder_factory=Sink,materialize=False)
    for i in range(count):
        v=visible.get(i,[]);recorder.push(dict(world_frame_index=i,timestamp_s=i/fps,rgb=f'{i}.png'),v,v)
    return recorder.finish()


def check():
    checks={}
    with tempfile.TemporaryDirectory() as t:
        base=Path(t)
        # 1. exactly 5 frames before first / after last visible frame
        ev=events(base/'a',{i:['x'] for i in range(40,45)})
        assert len(ev)==1
        frames=[f['world_frame_index'] for f in ev[0]['frames']]
        assert frames==list(range(35,50)),frames
        assert ev[0]['padding_frames']==5 and ev[0]['boundary_complete']
        checks['five_frames_before_and_after']=True
        # 2. padding_s legacy still works, padding_frames wins and is exact (5/30 s float safe)
        r=EventRecorder(base/'b',None,30,8,8,padding_s=5/30,encoder_factory=Sink,materialize=False)
        assert r.pad==5
        checks['padding_s_float_safe']=True
        # 3. start/end truncation not claimed complete
        ev=events(base/'c',{2:['x']},count=50)
        assert ev[0]['start_truncated'] and not ev[0]['boundary_complete']
        checks['edge_truncation_marked']=True
        # 4. measurement rows: centroid, pixel count, brightness
        h=w=8;mask=np.zeros((h,w),np.uint16);mask[2:4,3:6]=1  # 2 rows x 3 cols
        aux=mask.copy();aux[2:4,6]=1
        rgb=np.zeros((h,w,3),np.uint8);rgb[2:4,3:6]=[100,50,10]
        rows=frame_rows(mask,aux,rgb,n_targets=2)
        assert len(rows)==1
        r0=rows[0]
        assert r0['target']==1 and r0['pixels']==6 and r0['aux_pixels']==8
        assert abs(r0['u']-4.5)<1e-9 and abs(r0['v']-3.0)<1e-9,(r0['u'],r0['v'])  # pixel-edge coords: cols 3..5 centres 3.5,4.5,5.5
        assert r0['bbox']==[3,2,6,4] and r0['brightness']==6*(100+50+10)
        checks['centroid_pixels_brightness']=True
        # 5. table round trip and event reconstruction matches recorder
        vis={i:['x'] for i in list(range(40,45))+list(range(48,50))}
        ev=events(base/'d',vis,count=100)
        wr=MeasurementWriter(base/'meas',chunk_frames=16)
        for i in range(100):
            if i in vis:
                wr.add('sat-01',i,i/30,[dict(target=1,u=1.0,v=2.0,pixels=3,aux_pixels=3,brightness=10.0,bbox=[0,0,1,1])],
                       observer=dict(position_m=[7e6,0,0],velocity_m_s=[0,7500,0],quaternion=[0,0,0,1]),truth=[dict(target=1,position_m=[1,2,3],velocity_m_s=[0,0,0])])
        wr.close()
        table=read_measurements(base/'meas')
        assert len(table['frame'])==len(vis)
        rebuilt=reconstruct_events(table,fps=30,pad=5,total_frames=100)
        assert [(e['first_frame'],e['last_frame']) for e in rebuilt]==[(35,54)],rebuilt
        assert [(e['first_frame'],e['last_frame']) for e in rebuilt]==[(ev[0]['frames'][0]['world_frame_index'],ev[0]['frames'][-1]['world_frame_index'])]
        checks['table_rebuilds_event_list']=True
        # 6. provenance
        p=base/'f.txt';p.write_text('abc')
        assert sha256_file(p)=='ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
        state=git_state(ROOT)
        assert len(state['commit'])==40 and isinstance(state['dirty'],bool)
        try:require_clean(dict(commit='x'*40,dirty=True),allow_dirty=False)
        except RuntimeError:pass
        else:raise AssertionError('dirty tree accepted')
        assert require_clean(dict(commit='x'*40,dirty=True),allow_dirty=True)['oracle_dirty_override']
        checks['sha256_commit_dirty_refusal']=True
        line=progress_line('x',30,120,12.0)
        assert '25.0%' in line and '[' in line and ']' in line,line
        checks['progress_bar_percent']=True
    # orbit-usable filter: >=2 lit frames; 1 px allowed; unlit or single-frame rejected
    from adapter.measurements import event_usability,drop_event_rows
    wr=MeasurementWriter(base/'m2')
    row=lambda px,b:[dict(target=1,u=1.0,v=1.0,pixels=px,aux_pixels=px,brightness=b,bbox=[0,0,1,1])]
    o=dict(position_m=[0,0,0],velocity_m_s=[0,0,0],quaternion=[0,0,0,1]);tr=[dict(target=1,position_m=[0,0,0],velocity_m_s=[0,0,0])]
    for f,b in ((10,5.0),(11,5.0),(50,5.0),(90,0.0),(91,0.0),(70,3.0),(71,0.0)):wr.add('a',f,f/30,row(1,b),o,tr)
    wr.close();tb=read_measurements(base/'m2')
    ev=[dict(observer_id='a',first_frame=5,last_frame=16),dict(observer_id='a',first_frame=45,last_frame=55),dict(observer_id='a',first_frame=85,last_frame=96),dict(observer_id='a',first_frame=65,last_frame=76)]
    assert [u['usable'] for u in event_usability(tb,ev)]==[True,False,False,False]
    assert drop_event_rows(base/'m2',ev[1:])==5 and len(read_measurements(base/'m2')['frame'])==2
    checks['orbit_usable_filter_two_lit_frames_1px_ok']=True
    import py_compile
    for f in ('tools/run_autonomous_world.py','adapter/autonomous_world.py'):py_compile.compile(str(ROOT/f),doraise=True)
    checks['wired_modules_compile']=True
    report=dict(status='passed',evidence_kind='project-validated',scope='T01 python layer; synthetic frames, not Unreal',checks=checks)
    (ROOT/'docs/validation/t01-tracer.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report))


if __name__=='__main__':check()
