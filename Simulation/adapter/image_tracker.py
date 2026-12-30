"""Replaceable small image-space track baseline; IDs are not world identities."""
import math


class ImageTracks:
    def __init__(self,max_gap=15,max_distance_px=128):
        self.max_gap=max_gap;self.max_distance=max_distance_px;self.next_id=1;self.tracks={}

    def update(self,candidates,frame_index):
        assigned=set();output=[]
        self.tracks={k:v for k,v in self.tracks.items() if frame_index-v['frame']<=self.max_gap}
        for candidate in sorted(candidates,key=lambda c:c['area'],reverse=True):
            box=candidate['bbox_xyxy'];center=[(box[0]+box[2])/2,(box[1]+box[3])/2];scores=[]
            for identity,track in self.tracks.items():
                if identity in assigned:continue
                dt=frame_index-track['frame'];predicted=[track['center'][i]+track['velocity'][i]*dt for i in (0,1)]
                distance=math.dist(center,predicted)
                if distance<=self.max_distance:scores.append((distance,identity))
            identity=min(scores)[1] if scores else self.next_id
            if not scores:self.next_id+=1
            previous=self.tracks.get(identity);velocity=[0.,0.] if previous is None else [(center[i]-previous['center'][i])/max(1,frame_index-previous['frame']) for i in (0,1)]
            self.tracks[identity]=dict(center=center,velocity=velocity,frame=frame_index);assigned.add(identity)
            output.append(dict(candidate,track_id=identity,image_centroid_px=center,image_velocity_px_per_frame=velocity,identity_scope='observer clip; predicted image track, not ground-truth instance'))
        return output
