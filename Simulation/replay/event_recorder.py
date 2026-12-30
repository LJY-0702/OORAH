"""Camera event boundaries on a dense simulation-time grid, independent of AI.

Masks start events. Conservative in-frame geometry keeps an already seen
target alive through occlusion. Geometry alone cannot start an event.
"""
from collections import deque
import json
import math
import os
from pathlib import Path
import shutil
from replay.live_video import LiveVideo


# Files that every event keeps, whatever its storage mode; sensor/ exists in sensor mode only (V2-13).
M1_FILES = ('rgb', 'instance', 'sensor', 'labels.jsonl', 'manifest.json')


def m1_event_bytes(folder):
    """Bytes of these files in one event folder."""
    folder = Path(folder)
    return sum(f.stat().st_size for name in M1_FILES for f in ([folder/name] if (folder/name).is_file() else (folder/name).rglob('*')) if f.is_file())


class EventRecorder:
    def __init__(self, output, ffmpeg, fps, width, height, padding_s=0.5,
                 encoder_factory=LiveVideo, materialize=True, event_callback=None, padding_frames=None,
                 full_decider=None, observer_id=None, completed=None):
        if fps <= 0 or padding_s < 0 or not math.isfinite(padding_s):
            raise ValueError('Positive FPS and finite nonnegative padding required')
        if padding_frames is not None and (int(padding_frames) != padding_frames or padding_frames < 0):
            raise ValueError('padding_frames must be a nonnegative integer')
        self.output = Path(output)
        self.ffmpeg, self.fps, self.width, self.height = ffmpeg, fps, width, height
        # padding_frames (exact): pad frames before the first and after the last in-frame frame.
        # legacy padding_s keeps the earlier rule: pad frames after the first out-of-frame frame.
        self.pad = int(padding_frames) if padding_frames is not None else math.ceil(round(padding_s * fps, 9))
        self.tail = self.pad if padding_frames is not None else self.pad + 1
        self.padding_s = self.pad / fps if padding_frames is not None else padding_s
        self.factory = encoder_factory
        self.materialize = materialize
        self.event_callback = event_callback
        self.full_decider = full_decider
        self.observer_id = observer_id if observer_id is not None else self.output.name
        self.buffer = deque(maxlen=self.pad + 1)
        self.active = None
        self.completed = list(completed) if completed is not None else []
        self.previous = None

    def push(self, frame, visible_ids, in_frame_ids):
        """frame carries world_frame_index, timestamp_s, rgb and synchronized paths."""
        index = frame['world_frame_index']
        if self.previous is not None and index != self.previous + 1:
            if self.active is not None or index <= self.previous:
                raise ValueError('Event recorder requires contiguous frames; cannot skip active events or reverse time')
            self.buffer.clear()
        if abs(frame['timestamp_s'] - index / self.fps) > 1e-6:
            raise ValueError('Frame timestamp differs from the world grid')
        self.previous = index
        visible_ids, in_frame_ids = set(visible_ids), set(in_frame_ids)
        self.buffer.append(dict(frame))
        if self.active is None and visible_ids:
            folder = self.output / f'event-{len(self.completed)+1:06d}'
            folder.mkdir(parents=True, exist_ok=False)
            seq = len(self.completed) + 1
            if self.full_decider is not None:
                try:
                    is_full = bool(self.full_decider(self.observer_id, seq))
                except TypeError:
                    is_full = bool(self.full_decider(seq))
            else:
                is_full = True
            storage_mode = 'full' if is_full else 'm1_subset'
            encoder = self.factory(folder, self.ffmpeg, self.fps, self.width, self.height) if is_full else None
            self.active = dict(
                folder=folder,
                storage=storage_mode,
                is_full=is_full,
                encoder=encoder,
                frames=[],
                target_ids=set(),
                first_visible_frame=index,
                last_visible_frame=index,
                last_in_frame=index,
                start_truncated=len(self.buffer) < self.pad + 1
            )
            if self.materialize:
                (folder / 'rgb').mkdir(exist_ok=True)
                (folder / 'instance').mkdir(exist_ok=True)
                self.active['labels_log'] = (folder / 'labels.jsonl').open('w', encoding='utf-8')
                if is_full:
                    (folder / 'astronomy').mkdir(exist_ok=True)
                    self.active['annotation_log'] = (folder / 'annotations.jsonl').open('w', encoding='utf-8')
                    self.active['links_log'] = (folder / 'capture-links.jsonl').open('w', encoding='utf-8')
                    self.active['world_log'] = (folder / 'worldstate.jsonl').open('w', encoding='utf-8')
            if self.event_callback:
                self.event_callback('event_encoder_started', index)
            for buffered in self.buffer:
                self._write(buffered)
        elif self.active is not None:
            self._write(frame)
        if self.active is None:
            return
        active = self.active
        active['target_ids'].update(visible_ids)
        if visible_ids:
            active['last_visible_frame'] = index
        if visible_ids or active['target_ids'] & in_frame_ids:
            active['last_in_frame'] = index
        elif index >= active['last_in_frame'] + self.tail:
            self._finish(False)

    def _write(self, frame):
        is_full = self.active['is_full']
        if is_full and self.active.get('encoder') is not None:
            self.active['encoder'].write(frame['rgb'])

        index = len(self.active['frames'])
        folder = self.active['folder']

        if self.materialize:
            if 'labels_log' in self.active:
                lbl_line = json.dumps(
                    {
                        'world_frame_index': frame['world_frame_index'],
                        'targets': frame.get('_labels', []),
                    },
                    separators=(',', ':')
                ) + '\n'
                self.active['labels_log'].write(lbl_line)

            if is_full:
                stored = {k: v for k, v in frame.items() if not k.startswith('_')}
                for source_key, subdir in (('rgb', 'rgb'), ('instance_mask', 'instance'), ('unoccluded_instance_mask', 'unoccluded'), ('sensor', 'sensor')):
                    if source_key not in frame:
                        continue
                    (folder / subdir).mkdir(exist_ok=True)
                    target = folder / subdir / f'{index:06d}.png'
                    try:
                        os.link(frame[source_key], target)
                    except OSError:
                        shutil.copyfile(frame[source_key], target)
                    stored['source_' + source_key] = frame[source_key]
                    stored[source_key] = str(target.relative_to(folder)).replace('\\', '/')

                if callable(frame.get('_annotation')):
                    annotation_raw = frame['_annotation']()
                else:
                    annotation_raw = frame.get('_annotation')

                if annotation_raw is not None:
                    annotation = json.loads(json.dumps(annotation_raw))
                    annotation['inputs']['rgb_file'] = stored['rgb']
                    annotation['truth']['mask_file'] = stored['instance_mask']
                    self.active['annotation_log'].write(json.dumps(annotation, separators=(',', ':')) + '\n')

                if '_capture_link' in frame:
                    link = dict(frame['_capture_link'], event_frame_index=index, event_timestamp_s=index / self.fps)
                    if frame.get('_directions_file'):
                        target = folder / 'astronomy' / f'{index:06d}.npz'
                        try:
                            os.link(frame['_directions_file'], target)
                        except OSError:
                            shutil.copyfile(frame['_directions_file'], target)
                        if 'astronomy' in link:
                            link['astronomy'] = dict(
                                link['astronomy'],
                                directions_file=str(target.relative_to(folder)).replace('\\', '/')
                            )
                    self.active['links_log'].write(json.dumps(link, separators=(',', ':')) + '\n')

                if '_worldstate' in frame:
                    self.active['world_log'].write(json.dumps(frame['_worldstate'], separators=(',', ':')) + '\n')

                stored['annotations_file'] = 'annotations.jsonl'
                stored['capture_links_file'] = 'capture-links.jsonl'
                stored['labels_file'] = 'labels.jsonl'
            else:
                for source_key, subdir in (('rgb', 'rgb'), ('instance_mask', 'instance'), ('sensor', 'sensor')):
                    if source_key not in frame:
                        continue
                    (folder / subdir).mkdir(exist_ok=True)
                    target = folder / subdir / f'{index:06d}.png'
                    try:
                        os.link(frame[source_key], target)
                    except OSError:
                        shutil.copyfile(frame[source_key], target)

                stored = {
                    'world_frame_index': frame['world_frame_index'],
                    'timestamp_s': frame['timestamp_s'],
                    'rgb': f'rgb/{index:06d}.png',
                    'instance_mask': f'instance/{index:06d}.png',
                    'source_rgb': frame['rgb'],
                    'source_instance_mask': frame['instance_mask'],
                    'labels_file': 'labels.jsonl',
                }
                if 'sensor' in frame:
                    stored['sensor'] = f'sensor/{index:06d}.png'
        else:
            stored = {k: v for k, v in frame.items() if not k.startswith('_')}

        self.active['frames'].append(stored)

    def _finish(self, end_truncated):
        active = self.active
        is_full = active['is_full']
        if is_full:
            video = active['encoder'].finish() if active.get('encoder') is not None else None
            if self.materialize:
                active['annotation_log'].close()
                active['links_log'].close()
                active['world_log'].close()
                if 'labels_log' in active:
                    active['labels_log'].close()
        else:
            video = None
            if self.materialize:
                if 'labels_log' in active:
                    active['labels_log'].close()

        manifest = dict(
            status='completed',
            storage=active['storage'],
            trigger='renderer_instance_mask',
            boundary='seen target retains target-only mask pixels through background occlusion; ends after last qualifying rasterized frame',
            padding_s=self.padding_s,
            padding_frames=self.pad,
            tail_frames_after_last_in_frame=self.tail,
            first_visible_world_frame=active['first_visible_frame'],
            last_visible_world_frame=active['last_visible_frame'],
            last_in_frame_world_frame=active['last_in_frame'],
            first_out_of_frame_world_frame=None if end_truncated else active['last_in_frame'] + 1,
            start_truncated=active['start_truncated'],
            end_truncated=end_truncated,
            boundary_complete=not (active['start_truncated'] or end_truncated),
            target_ids=sorted(active['target_ids']),
            frames=active['frames'],
            video=video,
        )
        if 'sensor' in active['frames'][0]:
            manifest.update(image_format='bastion.sensor-image/1', trigger='expected_target_light')
        (active['folder'] / 'manifest.json').write_text(
            json.dumps(manifest, indent=2, allow_nan=False) + '\n',
            encoding='utf-8'
        )
        self.completed.append(dict(directory=str(active['folder']), **manifest))
        if self.event_callback:
            self.event_callback('event_finalized', active['frames'][-1]['world_frame_index'])
        self.active = None

    def finish(self):
        if self.active is not None:
            self._finish(True)
        return self.completed

    def abort(self):
        if self.active is not None:
            if self.active.get('encoder') is not None:
                self.active['encoder'].abort()
            if self.materialize:
                for log_name in ('annotation_log', 'links_log', 'world_log', 'labels_log'):
                    if log_name in self.active:
                        self.active[log_name].close()
            self.active = None
