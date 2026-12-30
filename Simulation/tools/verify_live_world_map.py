"""Verify trajectory positions, single-pixel identities and stale-highlight clearing."""
import json
from pathlib import Path
import struct
import sys
import tempfile
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.live_world_map import LiveWorld


def main():
    test_root=Path(__file__).resolve().parents[1]/'outputs'
    with tempfile.TemporaryDirectory(prefix='bastion-live-map-',dir=test_root) as directory:
        run=Path(directory);(run/'native/spool').mkdir(parents=True)
        scenario=dict(epoch_utc='2026-10-14T00:00:00Z',objects=[dict(instance_id=10001),dict(instance_id=10002)],observers=[dict(observer_id='satellite-01')])
        (run/'scenario.json').write_text(json.dumps(scenario))
        states=np.zeros((2,5,6),dtype='<f8');states[:,:,0]=7000000;states[:,:,4]=10;states[1,:,1]=20
        (run/'native/trajectory.bin').write_bytes(struct.pack('<8sIIQdd',b'BSTTRJ02',2,5,2,2,2)+states.tobytes())
        meta=dict(observer_id='satellite-01',timestamp_s=1,capture_index=0,width=2,height=2)
        encoded=json.dumps(meta).encode();mask=np.array([0,2,0,0],dtype='<u2').tobytes()
        (run/'native/spool/000000000.pkt').write_bytes(struct.pack('<I',len(encoded))+encoded+bytes(16)+mask+bytes(8))
        live=LiveWorld(run);first=live.snapshot(dict(elapsed_s=1))
        assert len(first['entities'])==3
        assert first['entities'][0]['position_m']==[7000000,10,0]
        assert first['captures'][0]['targets']==['10002'], 'One pixel must highlight its world identity'
        assert live.jpeg and first['preview']['observer_id']=='satellite-01'
        live.cached_at=0;expired=live.snapshot(dict(elapsed_s=2))
        # A packet older than one simulated second must not leave stale highlights.
        meta['timestamp_s']=0;encoded=json.dumps(meta).encode()
        (run/'native/spool/000000000.pkt').write_bytes(struct.pack('<I',len(encoded))+encoded+bytes(16)+mask+bytes(8))
        live.cached_at=0;expired=live.snapshot(dict(elapsed_s=2))
        assert expired['captures']==[] and live.jpeg is None
        del live.states
    print(json.dumps(dict(status='passed',single_pixel_identity=True,trajectory_interpolation=True,stale_highlights_cleared=True)))


if __name__=='__main__':main()
