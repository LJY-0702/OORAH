"""Retain Pillow wheel's upstream notices and metadata verbatim."""
import hashlib
import json
from pathlib import Path
import zipfile
ROOT=Path(__file__).resolve().parents[1]
lock=json.loads((ROOT/'dependencies/mask-decoder.lock.json').read_text(encoding='utf-8-sig'))
wheel_path=ROOT/'.setup-cache/mask-decoder'/lock['filename']
if hashlib.sha256(wheel_path.read_bytes()).hexdigest()!=lock['sha256']:raise ValueError('Pillow wheel hash mismatch')
destination_root=ROOT/'dependencies/notices/Pillow'
with zipfile.ZipFile(wheel_path) as archive:
    for name in archive.namelist():
        if '.dist-info/' not in name or name.endswith('/'):continue
        relative=name.split('.dist-info/',1)[1]
        if 'license' not in relative.lower() and relative!='METADATA':continue
        destination=destination_root/relative
        if not destination.resolve().is_relative_to(destination_root.resolve()):raise ValueError(name)
        destination.parent.mkdir(parents=True,exist_ok=True);destination.write_bytes(archive.read(name))
print('Pillow notices retained verbatim')
