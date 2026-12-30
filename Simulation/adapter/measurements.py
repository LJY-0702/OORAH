"""Per-frame measurement table (input for M3): one row per target per frame in which it has any mask pixel.

Replaces per-frame JSON annotations for non-event frames. Columns are binary npz chunks.
Pixel coordinates use top-left pixel edges, so a pixel centre is at +0.5.
"""
import json
from pathlib import Path
import numpy as np

SCALARS=[('frame','<i8'),('t','<f8'),('target','<i4'),('u','<f8'),('v','<f8'),('pixels','<i4'),('aux_pixels','<i4'),('brightness','<f8')]
VECTORS=[('bbox',4,'<i4'),('obs_pos_m',3,'<f8'),('obs_vel_m_s',3,'<f8'),('obs_quat_xyzw',4,'<f8'),('tgt_pos_m',3,'<f8'),('tgt_vel_m_s',3,'<f8')]


def frame_rows(mask,aux,rgb,n_targets):
    """mask/aux: HxW uint labels (0=none); rgb: HxWx(>=3). Returns list of per-target dicts."""
    h,w=mask.shape
    counts=np.bincount(mask.ravel(),minlength=n_targets+1);aux_counts=np.bincount(aux.ravel(),minlength=n_targets+1)
    present=np.flatnonzero((counts[1:n_targets+1]>0)|(aux_counts[1:n_targets+1]>0))+1
    if not len(present):return []
    idx=np.flatnonzero(mask.ravel());labels=mask.ravel()[idx];ys,xs=np.divmod(idx,w)
    total=rgb.reshape(h*w,-1)[idx,:3].astype(np.float64).sum(axis=1)
    sx=np.bincount(labels,weights=xs+.5,minlength=n_targets+1);sy=np.bincount(labels,weights=ys+.5,minlength=n_targets+1)
    sb=np.bincount(labels,weights=total,minlength=n_targets+1)
    rows=[]
    for k in present:
        n=int(counts[k])
        if n:
            sel=labels==k;bbox=[int(xs[sel].min()),int(ys[sel].min()),int(xs[sel].max())+1,int(ys[sel].max())+1]
            u,v,b=sx[k]/n,sy[k]/n,float(sb[k])
        else:u=v=float('nan');b=0.0;bbox=[-1,-1,-1,-1]
        rows.append(dict(target=int(k),u=float(u),v=float(v),pixels=n,aux_pixels=int(aux_counts[k]),brightness=b,bbox=bbox))
    return rows


class MeasurementWriter:
    def __init__(self,folder,chunk_frames=512,observers=None,chunks=0):
        self.folder=Path(folder);self.folder.mkdir(parents=True,exist_ok=True);self.limit=chunk_frames
        self.observers=list(observers) if observers is not None else [];self.rows=[];self.frames=0;self.chunks=int(chunks)
    def add(self,observer_id,frame,t,rows,observer,truth):
        if observer_id not in self.observers:self.observers.append(observer_id)
        oi=self.observers.index(observer_id);by={x['target']:x for x in truth}
        for r in rows:
            x=by[r['target']];self.rows.append((oi,frame,t,r,observer,x))
        self.frames+=1
        if len(self.rows)>=self.limit*50:self.flush()
    def flush(self):
        if not self.rows:return
        n=len(self.rows);cols=dict(observer=np.empty(n,'<i4'))
        for name,dt in SCALARS:cols[name]=np.empty(n,dt)
        for name,k,dt in VECTORS:cols[name]=np.empty((n,k),dt)
        for i,(oi,frame,t,r,o,x) in enumerate(self.rows):
            cols['observer'][i]=oi;cols['frame'][i]=frame;cols['t'][i]=t
            for name in ('target','u','v','pixels','aux_pixels','brightness'):cols[name][i]=r[name]
            cols['bbox'][i]=r['bbox'];cols['obs_pos_m'][i]=o['position_m'];cols['obs_vel_m_s'][i]=o['velocity_m_s'];cols['obs_quat_xyzw'][i]=o['quaternion']
            cols['tgt_pos_m'][i]=x['position_m'];cols['tgt_vel_m_s'][i]=x['velocity_m_s']
        self.chunks+=1;np.savez_compressed(self.folder/f'measurements-{self.chunks:06d}.npz',**cols);self.rows=[]
    def close(self):
        self.flush()
        (self.folder/'index.json').write_text(json.dumps(dict(observers=self.observers,chunks=self.chunks,frames_with_targets_or_any=self.frames,
            columns=['observer']+[c[0] for c in SCALARS]+[c[0] for c in VECTORS],pixel_convention='top_left_edges_pixel_centers_half',table_version=1)),encoding='utf-8')


def read_measurements(folder):
    folder=Path(folder);index=json.loads((folder/'index.json').read_text(encoding='utf-8'));parts=[]
    for i in range(1,index['chunks']+1):
        with np.load(folder/f'measurements-{i:06d}.npz') as z:parts.append({k:z[k] for k in z.files})
    tver=int(index.get('table_version',1))
    if not parts:return dict(observers=index['observers'],frame=np.empty(0,'<i8'),table_version=tver)
    table={k:np.concatenate([p[k] for p in parts]) for k in parts[0]};table['observers']=index['observers']
    table['table_version']=tver
    return table


def reconstruct_events(table,fps,pad,total_frames):
    """Rebuild event list per observer using the same rule as replay.event_recorder with padding_frames."""
    out=[]
    for oi,name in enumerate(table['observers']):
        sel=table['observer']==oi if 'observer' in table else slice(None)
        frames=table['frame'][sel];seen=table['pixels'][sel];inframe=(table['pixels'][sel]>0)|(table['aux_pixels'][sel]>0)
        per={}
        for f,s,i in zip(frames.tolist(),seen.tolist(),inframe.tolist()):
            a=per.setdefault(f,[False,False]);a[0]|=s>0;a[1]|=i
        active=None
        for f in sorted(per):
            vis,inf=per[f]
            if active and f>active['last_in']+pad:out.append(active);active=None
            if active is None:
                if vis:active=dict(observer_id=name,first_visible=f,last_in=f)
            elif inf:active['last_in']=f
        if active:out.append(active)
    result=[]
    for e in out:
        result.append(dict(observer_id=e['observer_id'],first_visible=e['first_visible'],last_in_frame=e['last_in'],
            first_frame=max(0,e['first_visible']-pad),last_frame=min(total_frames-1,e['last_in']+pad)))
    return result


def event_usability(table,events,min_frames=2):
    """Orbit-usable test per saved event: >= min_frames frames in which the target has mask pixels AND signal (brightness>0).
    Two frames give a line of sight plus angular rate, enough to constrain a candidate orbit; a 1 px centroid is accurate
    to <1 px, so size alone does not disqualify. `events` need observer_id and first/last world frame (window)."""
    out=[]
    names=list(table['observers']);obs=table.get('observer')
    for e in events:
        if e['observer_id'] not in names:out.append(dict(lit_frames=0,usable=False));continue
        sel=(obs==names.index(e['observer_id']))&(table['frame']>=e['first_frame'])&(table['frame']<=e['last_frame'])&(table['pixels']>0)&(table['brightness']>0)
        n=len(set(table['frame'][sel].tolist()));out.append(dict(lit_frames=n,usable=n>=min_frames))
    return out


def drop_event_rows(table_folder,rejected,keep_chunk_frames=512):
    """Rewrite the measurement table without rows that fall inside rejected event windows."""
    table=read_measurements(table_folder);names=list(table['observers']);n=len(table['frame'])
    if not n:return 0
    drop=np.zeros(n,bool)
    for e in rejected:
        drop|=(table['observer']==names.index(e['observer_id']))&(table['frame']>=e['first_frame'])&(table['frame']<=e['last_frame'])
    folder=Path(table_folder)
    for f in folder.glob('measurements-*.npz'):f.unlink()
    keep=~drop;cols=[k for k in table if k not in ('observers','table_version')]
    np.savez_compressed(folder/'measurements-000001.npz',**{k:table[k][keep] for k in cols})
    index=json.loads((folder/'index.json').read_text(encoding='utf-8'));index.update(chunks=1,rows_dropped_not_orbit_usable=int(drop.sum()))
    (folder/'index.json').write_text(json.dumps(index),encoding='utf-8');return int(drop.sum())
