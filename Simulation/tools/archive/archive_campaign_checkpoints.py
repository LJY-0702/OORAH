"""Archive atomic coarse checkpoints once per simulated day, without new physics."""
import argparse,gzip,json,os,time
from pathlib import Path


def archive(folder):
    roots=[folder/f'monitor-world-{i:02d}' for i in (1,2)]
    while True:
        finished=0
        for root in roots:
            path=root/'checkpoint.json';progress=root/'progress.json'
            if not path.exists():continue
            try:
                raw=path.read_bytes();data=json.loads(raw);day=int(data['elapsed_s']//86400)
                destination=root/'daily-checkpoints';destination.mkdir(exist_ok=True)
                target=destination/f'day-{day:06d}.json.gz'
                if not target.exists():
                    pending=target.with_suffix('.pending');pending.write_bytes(gzip.compress(raw));os.replace(pending,target)
                if progress.exists() and json.loads(progress.read_text()).get('status')=='coarse_monitor_completed':finished+=1
            except (PermissionError,json.JSONDecodeError):
                continue # Windows transient sharing while an atomic rename completes.
        if finished==len(roots):return
        time.sleep(1)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--campaign',required=True,type=Path);a=p.parse_args();archive(a.campaign.resolve())
