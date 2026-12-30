"""Check central CRT; use Microsoft's signed installer with normal UAC."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import urllib.request

URL = 'https://aka.ms/vc14/vc_redist.x64.exe'
MINIMUM = (14, 51, 36231)


def powershell(script):
    program = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    return subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-Command', script],
                          capture_output=True, text=True)


def installed():
    script = "$ErrorActionPreference='Stop'; try { "
    for name in ('msvcp140.dll', 'vcruntime140.dll', 'vcruntime140_1.dll'):
        script += (f"$v=(Get-Item -LiteralPath (Join-Path $env:SystemRoot 'System32/{name}')).VersionInfo; "
                   "$n=[Version]::new($v.FileMajorPart,$v.FileMinorPart,$v.FileBuildPart); "
                   "if($n -lt [Version]'14.51.36231'){exit 2}; ")
    script += 'exit 0 } catch { exit 2 }'
    return powershell(script).returncode == 0


def ensure_vc_runtime(root):
    if installed():
        return
    print(json.dumps(dict(stage='microsoft_runtime_required', minimum='14.51.36231', source=URL)), flush=True)
    cache = root / '.setup-cache/microsoft-vc'
    cache.mkdir(parents=True, exist_ok=True)
    installer = cache / 'vc_redist.x64.exe'
    partial = installer.with_suffix('.exe.partial')
    with urllib.request.urlopen(URL, timeout=60) as source, partial.open('wb') as output:
        while block := source.read(1024 * 1024):
            output.write(block)
    partial.replace(installer)
    literal = "'" + str(installer).replace("'", "''") + "'"
    result = powershell(
        "$ErrorActionPreference='Stop'; "
        f"$s=Get-AuthenticodeSignature -LiteralPath {literal}; "
        "if($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch '(^|, )CN=Microsoft Corporation(,|$)'){exit 2}; "
        f"$v=(Get-Item -LiteralPath {literal}).VersionInfo.FileVersion; "
        "@{signer=$s.SignerCertificate.Subject;version=$v}|ConvertTo-Json -Compress")
    if result.returncode != 0:
        raise RuntimeError('Microsoft runtime installer signature validation failed; installer was not opened')
    record = json.loads(result.stdout)
    with installer.open('rb') as stream:
        record.update(source=URL, sha256=hashlib.file_digest(stream, 'sha256').hexdigest())
    (cache / 'setup.json').write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(dict(stage='opening_microsoft_installer', note='Approve normal Windows UAC if permitted')), flush=True)
    result = powershell(
        "$ErrorActionPreference='Stop'; "
        f"$p=Start-Process -FilePath {literal} -ArgumentList '/install','/passive','/norestart' -Verb RunAs -Wait -PassThru; exit $p.ExitCode")
    if result.returncode == 3010:
        raise RuntimeError('Microsoft runtime installed; restart Windows, then run setup again')
    if result.returncode != 0 or not installed():
        raise RuntimeError(f'Microsoft runtime setup not completed (exit {result.returncode}); see installer/UAC or contact lab administrator')
