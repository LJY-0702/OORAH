"""Offline map of recorded WorldState; no invented orbit or model truth input."""
import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}


def run_progress(run):
    launch=read_json(run/'launch.json')
    progress=read_json(run/'world/progress.json')
    final=read_json(run/'manifest.json')
    total=float(progress.get('total_s',launch.get('duration_s',0)))
    elapsed=max(0,min(float(progress.get('elapsed_s',0)),total))
    ready=final.get('status')=='completed' and read_json(run/'capture/map/manifest.json').get('status')=='completed' and (run/'capture/map/index.html').is_file()
    failed=final.get('status')=='failed' or progress.get('status')=='failed'
    return dict(elapsed_s=elapsed,total_s=total,percent=100*elapsed/total if total else 0,
                map_ready=ready and not failed,status='failed' if failed else ('map_ready' if ready else progress.get('status','starting')),
                phase=progress.get('phase',''),trajectory_percent=progress.get('trajectory_percent'),
                capture_inactive_speed_x=progress.get('capture_inactive_speed_x') if progress.get('capture_inactive_wall_s',0)>0 else None,
                captures=progress.get('captures',0),consumed_captures=progress.get('consumed_captures',0),
                gpu_readbacks_pending=progress.get('gpu_readbacks_pending',0),packet_writes_pending=progress.get('packet_writes_pending',0),consumer_backlog=progress.get('consumer_backlog',0),
                error=final.get('error',progress.get('error','')))


def export_world(path, coastlines=None, max_samples=1000):
    with path.open(encoding='utf-8') as source:
        count=sum(bool(line.strip()) for line in source)
    stride=max(1,math.ceil(max(0,count-1)/max(1,max_samples-1)))
    records=[];index=0
    with path.open(encoding='utf-8') as source:
        for line in source:
            if not line.strip():continue
            if index%stride==0 or index==count-1:records.append(json.loads(line))
            index+=1
    if not records:
        raise ValueError('WorldState contains no records')
    first=records[0]
    identities=[('observer',x['observer_id']) for x in first['observers']]+[('object',str(x['instance_id'])) for x in first['objects']]
    frames=[]
    for r in records:
        lookup={('observer',x['observer_id']):x['state'] for x in r['observers']}
        lookup.update({('object',str(x['instance_id'])):x['state'] for x in r['objects'] if x['exists']})
        states=[lookup[k]['position_m']+lookup[k]['velocity_m_s'] for k in identities]
        frames.append(dict(t=r['timestamp_s'],states=states))
    utc=datetime.fromisoformat(first['epoch_utc'].replace('Z','+00:00'))
    days=(utc-datetime(2000,1,1,12,tzinfo=timezone.utc)).total_seconds()/86400
    return dict(epoch=first['epoch_utc'],duration=frames[-1]['t'],backend=first['producer']['name'],
                source_record_count=count,display_sample_stride=stride,display_only_interpolation=True,
                era0=math.tau*((.7790572732640+1.00273781191135448*days)%1),
                entities=[dict(kind=k,id=i) for k,i in identities],frames=frames,coastlines=coastlines or [],
                provenance='同一 WorldState · 播放內插只供顯示，不改真值或實際軌道速度。地圖 Earth rotation 使用 UTC≈UT1，與目前渲染近似一致；高度以球形地球計算。海岸線：Natural Earth public domain（若已載入）。')


def build_map(worldstate, destination):
    """Deterministic artifact generation; directly openable without an LLM/server."""
    destination=Path(destination)
    destination.mkdir(parents=True,exist_ok=True)
    coast=ROOT/'viewer/coastlines.json'
    payload=export_world(Path(worldstate),json.loads(coast.read_text()) if coast.exists() else [])
    if payload['source_record_count']>1000:
        payload=build_chunks(Path(worldstate),destination,payload)
    encoded=json.dumps(payload,separators=(',',':'),allow_nan=False)
    (destination/'world.json').write_text(encoded,encoding='utf-8')
    html=(ROOT/'viewer/index.html').read_text(encoding='utf-8')
    loader="fetch('/world.json').then(r=>{if(!r.ok)throw Error('世界資料載入失敗');return r.json()})"
    if html.count(loader)!=1:raise ValueError('Map template loader changed; update standalone exporter')
    # Escape HTML delimiters so imported IDs cannot close the script element.
    embedded=encoded.replace('<','\\u003c').replace('>','\\u003e').replace('&','\\u0026')
    html=html.replace(loader,'Promise.resolve('+embedded+')')
    (destination/'index.html').write_text(html,encoding='utf-8')
    report=dict(status='completed',source_worldstate=str(Path(worldstate).resolve()),
        entity_count=len(payload['entities']),samples=payload.get('sample_count',len(payload['frames'])),source_record_count=payload['source_record_count'],display_sample_stride=payload['display_sample_stride'],
        first_time_s=payload['chunks'][0]['start'] if 'chunks' in payload else payload['frames'][0]['t'],last_time_s=payload['duration'],
        generated_by='deterministic Python exporter',requires_language_model=False,
        entry='index.html',data='world.json')
    (destination/'manifest.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    return report


def build_chunks(worldstate,destination,metadata):
    """Keep every stored time sample; load one hour at a time in the browser."""
    folder=destination/'chunks';folder.mkdir(exist_ok=True)
    identities=[(e['kind'],e['id']) for e in metadata['entities']]
    chunks=[];frames=[]
    def publish():
        number=len(chunks);name=f'chunks/{number:06d}.js'
        value=dict(index=number,frames=frames)
        text=json.dumps(value,separators=(',',':'),allow_nan=False).replace('<','\\u003c')
        (destination/name).write_text('window.bastionMapChunk('+text+');\n',encoding='utf-8')
        chunks.append(dict(index=number,start=frames[0]['t'],end=frames[-1]['t'],file=name))
    with worldstate.open(encoding='utf-8') as source:
        for line in source:
            if not line.strip():continue
            r=json.loads(line)
            lookup={('observer',x['observer_id']):x['state'] for x in r['observers']}
            lookup.update({('object',str(x['instance_id'])):x['state'] for x in r['objects'] if x['exists']})
            frame=dict(t=r['timestamp_s'],states=[lookup[key]['position_m']+lookup[key]['velocity_m_s'] for key in identities])
            frames.append(frame)
            if frames[-1]['t']-frames[0]['t']>=3600:
                publish();frames=[frame]
        if frames and (not chunks or len(frames)>1):publish()
    metadata['frames']=[]
    metadata['chunks']=chunks
    metadata['display_sample_stride']=1
    metadata['sample_count']=metadata['source_record_count']
    return metadata


def serve_run(run,port):
    from tools.live_world_map import LiveWorld
    live=None
    def live_state():
        nonlocal live
        if live is None:
            try:live=LiveWorld(run)
            except (OSError,ValueError,KeyError):
                return dict(timestamp_s=0,era0=0,entities=[],captures=[],preview=None,basis='正在準備共同軌跡；世界尚未開始。')
        return live.snapshot(run_progress(run))
    map_root=(run/'capture/map').resolve()
    progress_html=(ROOT/'viewer/progress.html').read_bytes()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            route=self.path.split('?',1)[0]
            if route=='/progress.json':
                body,mime=json.dumps(run_progress(run),allow_nan=False).encode(),'application/json'
            elif route=='/live.json':
                body,mime=json.dumps(live_state(),allow_nan=False).encode(),'application/json'
            elif route=='/live.jpg':
                live_state()
                if live is None or live.jpeg is None:self.send_error(404);return
                body,mime=live.jpeg,'image/jpeg'
            elif route in ('/','/index.html'):
                body=(map_root/'index.html').read_bytes() if run_progress(run)['map_ready'] else progress_html
                mime='text/html; charset=utf-8'
            elif route=='/world.json' or (route.startswith('/chunks/') and route.endswith('.js')):
                target=(map_root/route.lstrip('/')).resolve()
                if not target.is_relative_to(map_root) or not target.is_file():self.send_error(404);return
                body=target.read_bytes();mime='application/json' if route.endswith('.json') else 'application/javascript'
            else:self.send_error(404);return
            self.send_response(200);self.send_header('Content-Type',mime)
            self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(body)))
            self.end_headers();self.wfile.write(body)
        def log_message(self,*args):pass
    print(f'World progress / map: http://127.0.0.1:{port}',flush=True)
    ThreadingHTTPServer(('127.0.0.1',port),Handler).serve_forever()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--worldstate',type=Path)
    source.add_argument('--run',type=Path,help='Show live simulation progress, then its automatically generated map')
    parser.add_argument('--port',type=int,default=8765)
    parser.add_argument('--export',type=Path)
    parser.add_argument('--build',type=Path,help='Generate standalone map folder without starting a server')
    args=parser.parse_args()
    if args.run:
        if args.build or args.export:parser.error('--run cannot be combined with --build or --export')
        serve_run(args.run.resolve(),args.port);return
    if args.build:
        print(json.dumps(build_map(args.worldstate,args.build)));return
    coast=ROOT/'viewer/coastlines.json'
    payload=export_world(args.worldstate,json.loads(coast.read_text()) if coast.exists() else [])
    if args.export:
        args.export.parent.mkdir(parents=True,exist_ok=True)
        args.export.write_text(json.dumps(payload,separators=(',',':')),encoding='utf-8')
        return
    encoded=json.dumps(payload,separators=(',',':')).encode()
    html=(ROOT/'viewer/index.html').read_bytes()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in ('/','/index.html'): body,mime=html,'text/html; charset=utf-8'
            elif self.path=='/world.json': body,mime=encoded,'application/json'
            else: self.send_error(404);return
            self.send_response(200);self.send_header('Content-Type',mime);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    print(f'World map: http://127.0.0.1:{args.port}',flush=True)
    ThreadingHTTPServer(('127.0.0.1',args.port),Handler).serve_forever()


if __name__=='__main__':main()
