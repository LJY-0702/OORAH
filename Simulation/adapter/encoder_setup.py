"""Download the pinned upstream encoder on this user's first online setup."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import urllib.request
import zipfile


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def ensure_encoder(root, executable):
    lock = json.loads((root / 'dependencies/ffmpeg.lock.json').read_text(encoding='utf-8'))
    if executable.is_file():
        if digest(executable) != lock['ffmpeg_exe_sha256']:
            raise ValueError('Encoder executable hash mismatch; restore the pinned upstream version')
        return
    cache = root / '.setup-cache/ffmpeg'
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / lock['name']
    if not archive.is_file():
        partial = archive.with_suffix(archive.suffix + '.partial')
        print(json.dumps(dict(stage='downloading_encoder', bytes=lock['size_bytes'], source=lock['url'])), flush=True)
        with urllib.request.urlopen(lock['url'], timeout=60) as source, partial.open('wb') as destination:
            shutil.copyfileobj(source, destination, 1024 * 1024)
        if partial.stat().st_size != lock['size_bytes'] or digest(partial) != lock['sha256']:
            raise ValueError('Downloaded encoder archive hash/size mismatch')
        partial.replace(archive)
    if digest(archive) != lock['sha256']:
        raise ValueError('Cached encoder archive hash mismatch')
    folder = Path(lock['name']).stem
    with zipfile.ZipFile(archive) as package:
        # Only install the command used by this tool and the original license.
        for suffix in ('bin/ffmpeg.exe', 'LICENSE.txt'):
            name = f'{folder}/{suffix}'
            member = package.getinfo(name)
            relative = PurePosixPath(member.filename)
            destination = (cache / Path(*relative.parts)).resolve()
            if not destination.is_relative_to(cache.resolve()) or member.file_size > 512 * 1024 * 1024:
                raise ValueError('Unsafe upstream archive member')
            destination.parent.mkdir(parents=True, exist_ok=True)
            with package.open(member) as source, destination.open('wb') as output:
                shutil.copyfileobj(source, output, 1024 * 1024)
    if digest(executable) != lock['ffmpeg_exe_sha256']:
        raise ValueError('Installed encoder executable hash mismatch')
    print(json.dumps(dict(stage='encoder_ready', source='pinned upstream download')), flush=True)
