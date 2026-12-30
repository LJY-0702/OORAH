"""Retain verbatim upstream wheel notices with hash-locked astronomy inputs."""
import hashlib
import json
from pathlib import Path
import zipfile
ROOT=Path(__file__).resolve().parents[1]
lock=json.loads((ROOT/'dependencies/astronomy.lock.json').read_text(encoding='utf-8-sig'))
for row in lock['wheels']:
    path=ROOT/'.setup-cache/astronomy-wheels'/row['filename']
    if hashlib.sha256(path.read_bytes()).hexdigest()!=row['sha256']:raise ValueError(path)
    with zipfile.ZipFile(path) as wheel:
        for name in wheel.namelist():
            if '.dist-info/' not in name or name.endswith('/'):continue
            relative=name.split('.dist-info/',1)[1]
            if not ('license' in relative.lower() or 'copying' in relative.lower() or relative=='METADATA'):continue
            destination=ROOT/'dependencies/notices/astronomy'/row['name']/relative
            if not destination.resolve().is_relative_to((ROOT/'dependencies/notices/astronomy').resolve()):raise ValueError(name)
            destination.parent.mkdir(parents=True,exist_ok=True)
            data=wheel.read(name)
            # Line endings may differ after a git checkout; rewriting them would make the tree dirty and block runs.
            if destination.is_file() and destination.read_bytes().replace(b'\r\n',b'\n')==data.replace(b'\r\n',b'\n'):continue
            destination.write_bytes(data)
print('Verbatim wheel metadata and license notices preserved for '+str(len(lock['wheels']))+' pinned dependencies')
