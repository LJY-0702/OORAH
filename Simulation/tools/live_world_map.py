"""Read-only live display: trajectory interpolation and latest completed capture."""
import io
import json
import struct
import threading
import time
from datetime import datetime, timezone
import numpy as np
from PIL import Image


class LiveWorld:
    def __init__(self, run):
        self.run = run
        self.scenario = json.loads((run/'scenario.json').read_text(encoding='utf-8-sig'))
        with (run/'native/trajectory.bin').open('rb') as f:
            _, _, n, count, self.step, self.duration = struct.unpack('<8sIIQdd', f.read(40))
        self.states = np.memmap(run/'native/trajectory.bin', dtype='<f8', mode='r', offset=40, shape=(count,n,6))
        self.count = count
        self.entities = [dict(kind='object',id=str(e['instance_id'])) for e in self.scenario['objects']]+[dict(kind='observer',id=e['observer_id']) for e in self.scenario['observers']]
        epoch=datetime.fromisoformat(self.scenario['epoch_utc'].replace('Z','+00:00'))
        days=(epoch-datetime(2000,1,1,12,tzinfo=timezone.utc)).total_seconds()/86400
        self.era0=2*np.pi*((.7790572732640+1.00273781191135448*days)%1)
        self.lock=threading.Lock(); self.cached_at=0; self.cached={}; self.jpeg=None

    def snapshot(self, progress):
        with self.lock:
            if time.monotonic()-self.cached_at<2: return self.cached
            t=min(self.duration,max(0,progress['elapsed_s']))
            i=min(self.count-2,int(t/self.step)); u=(t-i*self.step)/self.step; h=self.step
            a,b=self.states[i],self.states[i+1]
            positions=(2*u**3-3*u*u+1)*a[:,:3]+(u**3-2*u*u+u)*h*a[:,3:]+(-2*u**3+3*u*u)*b[:,:3]+(u**3-u*u)*h*b[:,3:]
            captures=[]; newest=None
            # Only published packets; no writes, acknowledgements or locks on the producer.
            paths=sorted((self.run/'native/spool').glob('*.pkt'),reverse=True)
            seen=set()
            for path in paths[:64]:
                try:
                    with path.open('rb') as f:
                        length=struct.unpack('<I',f.read(4))[0]
                        if length>1000000: continue
                        meta=json.loads(f.read(length))
                        if t-meta['timestamp_s']>1: continue
                        if meta['observer_id'] in seen: continue
                        seen.add(meta['observer_id'])
                        w,ht=meta['width'],meta['height']; pixels=w*ht
                        rgb=f.read(pixels*4); labels=np.frombuffer(f.read(pixels*2),dtype='<u2')
                        ids=np.unique(labels); targets=[str(self.scenario['objects'][int(k)-1]['instance_id']) for k in ids if 0<k<=len(self.scenario['objects'])]
                        captures.append(dict(observer_id=meta['observer_id'],targets=targets,timestamp_s=meta['timestamp_s'],capture_index=meta['capture_index']))
                        if newest is None and len(rgb)==pixels*4:
                            image=Image.frombytes('RGBA',(w,ht),rgb,'raw','BGRA').convert('RGB'); image.thumbnail((512,512))
                            output=io.BytesIO();image.save(output,format='JPEG',quality=80);self.jpeg=output.getvalue();newest=captures[-1]
                except (OSError,ValueError,KeyError,struct.error): continue
            if newest is None: self.jpeg=None
            self.cached=dict(timestamp_s=t,era0=self.era0,entities=[dict(**e,position_m=p.tolist()) for e,p in zip(self.entities,positions)],captures=captures,preview=newest,
                basis='GMAT軌跡顯示內插；高亮來自最近已完成GPU擷取的實際mask，非正在GPU執行的精確瞬間。')
            self.cached_at=time.monotonic();return self.cached
