"""Verify complete, chronological event artifacts against their actual masks."""
import argparse
import hashlib
from itertools import zip_longest
import json
from pathlib import Path
import sys
import numpy as np
from PIL import Image
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from replay.annotations import mask_labels
from contracts.validate import validate


def verify(run):
    run=Path(run)
    manifest=json.loads((run/'capture/manifest.json').read_text(encoding='utf-8'))
    assert manifest['status']=='completed'
    assert manifest['native_session']['scene_initializations']==1
    events=[]
    for event in manifest['events']:
        folder=Path(event['directory']);saved=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        frames=saved['frames'];assert frames
        first=frames[0]['world_frame_index'];last=frames[-1]['world_frame_index']
        storage=saved.get('storage','full')
        fps=manifest['fps'];pad=saved['padding_frames']
        assert len(frames)==last-first+1
        if saved.get('image_format')=='bastion.sensor-image/1':  # V2-13
            for fr in frames:
                with Image.open(folder/fr['sensor']) as image:assert image.mode.startswith('I;16')
        if not saved['start_truncated']:assert first==saved['first_visible_world_frame']-pad
        if not saved['end_truncated']:assert last==saved['last_in_frame_world_frame']+saved.get('tail_frames_after_last_in_frame',pad+1)

        if storage=='m1_subset':
            assert saved.get('video') is None
            assert not (folder/'preview.mp4').exists()
            assert (folder/'labels.jsonl').is_file()
            lines=[ln.strip() for ln in (folder/'labels.jsonl').read_text(encoding='utf-8').splitlines() if ln.strip()]
            assert len(lines)==len(frames)
            for idx,fr in enumerate(frames):
                expected=first+idx
                entry=json.loads(lines[idx])
                assert entry['world_frame_index']==fr['world_frame_index']==expected
                assert fr['timestamp_s']==expected/fps
                assert (folder/fr['rgb']).is_file()
                mask_file=folder/fr['instance_mask']
                assert mask_file.is_file()
                width,height,labels=mask_labels(mask_file,'R+256*G')
                counts=np.bincount(labels,minlength=65536)
                targets=entry.get('targets',[])
                assert all(counts[t['mask_value']]==t['pixels'] for t in targets)
                active_mvs={t['mask_value'] for t in targets}
                nonzeros=set(np.flatnonzero(counts[1:])+1)
                assert nonzeros==active_mvs
        else:
            assert len(frames)==saved['video']['frame_count']==last-first+1
            handles=[(folder/name).open(encoding='utf-8') for name in ('annotations.jsonl','capture-links.jsonl','worldstate.jsonl')]
            try:
                count=0
                for index,rows in enumerate(zip_longest(*handles)):
                    assert None not in rows
                    annotation,link,world=[json.loads(x) for x in rows]
                    frame=frames[index];expected=first+index
                    assert annotation['frame_index']==world['frame_index']==frame['world_frame_index']==link['frame_index']==expected
                    assert annotation['timestamp_s']==world['timestamp_s']==frame['timestamp_s']==link['timestamp_s']==expected/fps
                    validate(annotation,'event annotation');validate(world,'event worldstate')
                    assert (folder/frame['rgb']).is_file()
                    mask=folder/frame['instance_mask']
                    # Encoding is fixed by mask values, including the old R-only subset.
                    width,height,labels=mask_labels(mask,'R+256*G')
                    counts=np.bincount(labels,minlength=65536)
                    assert all(counts[t['mask_value']]==t['visible_pixel_count'] for t in annotation['truth']['targets'])
                    if 'unoccluded_instance_mask' in frame:
                        _,_,potential=mask_labels(folder/frame['unoccluded_instance_mask'],'R+256*G')
                        histogram=np.bincount(potential,minlength=65536)
                        assert all(int(histogram[int(key)])==value for key,value in link['unoccluded_pixel_counts'].items())
                    if 'astronomy' in link:
                        directions=folder/link['astronomy']['directions_file']
                        assert hashlib.sha256(directions.read_bytes()).hexdigest()==link['astronomy']['directions_sha256']
                    count+=1
                assert count==len(frames)
            finally:
                for handle in handles:handle.close()
            assert hashlib.sha256((folder/saved['video']['file']).read_bytes()).hexdigest()==saved['video']['sha256']

        events.append(dict(observer_id=event['observer_id'],frame_count=len(frames),world_frame_range=[first,last],
            first_visible_world_frame=saved['first_visible_world_frame'],boundary_complete=saved['boundary_complete'],storage=storage))
    mapping=json.loads((run/'capture/map/manifest.json').read_text(encoding='utf-8'))
    assert mapping['status']=='completed' and mapping['requires_language_model'] is False
    return dict(evidence_kind='project-validated',passed=True,source_run=str(run.resolve()),
        scope='saved streaming events: mask histograms, synchronized world/camera data, decoded video hash (full) or labels.jsonl verification (m1_subset), padding and automatic map; not proof of full-month recall',
        scene_initializations=1,events=events,automatic_map=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--run',type=Path,required=True);parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args();report=verify(args.run);args.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8');print(json.dumps(report))
