"""Bounded capture ownership; repeated world times share immutable astronomy."""
from collections import Counter, deque
from pathlib import Path
import shutil


class CaptureScratch:
    def __init__(self, frames_root, directions_root, capacity):
        self.frames_root=Path(frames_root).resolve()
        self.directions_root=Path(directions_root).resolve()
        self.capacity=capacity
        self.by_camera={}
        self.references=Counter()

    def retain(self, observer_id, frame_folder, directions):
        frame_folder,directions=Path(frame_folder).resolve(),Path(directions).resolve()
        if frame_folder.parent!=self.frames_root or not frame_folder.name.isdigit():
            raise ValueError('Scratch capture is not a frame folder owned by this run')
        if not directions.is_relative_to(self.directions_root) or directions.name!='directions.npz':
            raise ValueError('Scratch directions escaped this run')
        pending=self.by_camera.setdefault(observer_id,deque())
        pending.append((frame_folder,directions));self.references[directions]+=1
        if len(pending)>self.capacity:self._release(*pending.popleft())

    def _release(self, frame_folder, directions):
        shutil.rmtree(frame_folder)
        self.references[directions]-=1
        if self.references[directions]==0:
            del self.references[directions]
            directions.unlink(missing_ok=True)
            try:directions.parent.rmdir()
            except OSError:pass  # Initial persistent star package may live here.

    def close(self):
        for pending in self.by_camera.values():
            while pending:self._release(*pending.popleft())
