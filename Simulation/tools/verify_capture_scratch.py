"""Regression: an old capture cannot delete a newer pre-roll's shared NPZ."""
from pathlib import Path
import sys
import tempfile
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from adapter.capture_scratch import CaptureScratch


with tempfile.TemporaryDirectory(dir=ROOT/'outputs',prefix='scratch-regression-') as temporary:
    root=Path(temporary);frames=root/'frames';directions=root/'apparent'
    frames.mkdir();directions.mkdir()
    pool=CaptureScratch(frames,directions,2)
    shared=directions/'satellite-30/000142/directions.npz';shared.parent.mkdir(parents=True);shared.write_bytes(b'original frozen directions')
    def capture(index,path):
        folder=frames/f'{index:06d}';folder.mkdir();(folder/'rgb.png').write_bytes(b'frame')
        pool.retain('satellite-30',folder,path)
    capture(0,shared);capture(1,shared)
    other=directions/'satellite-30/000143/directions.npz';other.parent.mkdir(parents=True);other.write_bytes(b'next frame')
    capture(2,other)
    assert shared.read_bytes()==b'original frozen directions'
    assert not (frames/'000000').exists() and (frames/'000001').exists()
    saved=root/'event-directions.npz'
    import os
    import shutil
    try:os.link(shared,saved)
    except OSError:shutil.copyfile(shared,saved)
    pool.close()
    assert not shared.exists() and saved.read_bytes()==b'original frozen directions'
    assert not pool.references
print('PASS: shared astronomy survives old-capture eviction; saved event survives scratch cleanup')
