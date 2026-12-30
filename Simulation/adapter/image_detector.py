"""Replaceable image-only residual detector; synthetic background reference.

No instance masks, target states or identity enter this detector. A real camera
requires a separately validated background estimator; this reference is ideal.
"""
import numpy as np


class BackgroundResidualDetector:
    def __init__(self,threshold=20,min_area=6):
        self.threshold=threshold;self.min_area=min_area

    def detect(self,rgb,background):
        if rgb.shape!=background.shape or rgb.ndim!=3:raise ValueError('RGB/reference shape mismatch')
        residual=np.max(np.abs(rgb.astype(np.int16)-background.astype(np.int16)),axis=2)
        selected=residual>self.threshold
        h,w=selected.shape;visited=np.zeros_like(selected);candidates=[]
        for y,x in zip(*np.nonzero(selected)):
            if visited[y,x]:continue
            queue=[(int(y),int(x))];visited[y,x]=True;points=[]
            while queue:
                py,px=queue.pop();points.append((py,px))
                for dy,dx in ((0,1),(0,-1),(1,0),(-1,0)):
                    ny,nx=py+dy,px+dx
                    if 0<=ny<h and 0<=nx<w and selected[ny,nx] and not visited[ny,nx]:
                        visited[ny,nx]=True;queue.append((ny,nx))
            if len(points)>=self.min_area:
                ys,xs=zip(*points);candidates.append(dict(bbox_xyxy=[min(xs),min(ys),max(xs)+1,max(ys)+1],area=len(points)))
        return dict(detected=bool(candidates),candidates=candidates,threshold=self.threshold,min_area=self.min_area,
                    input_scope='RGB + synthetic known-background RGB; no mask/target truth')
