"""Checks that a fresh git checkout can be installed and run (pure tier, no downloads).

1. Hashes of text files recorded in package manifests match the LF bytes git checks out (not a local CRLF copy).
2. BASTION-Lab-Setup.cmd runs entirely from its first line, so LF line endings cannot break it.
3. A failure report in lab-reports/ does not make the program version "dirty"; any other new file does.
4. Ensure-LabEnvironment.ps1 numbers its items correctly and fetches the files of lab-jobs.json; (Windows PowerShell 5.1, with a made-up gh)
   a download is put in place only when gh succeeded and the hash is right.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter.provenance import git_state  # noqa: E402

TEXT = {'.json', '.txt'}


def lf_sha256(path):
    return hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()


def check_package_hashes():
    checked = 0
    for manifest in sorted(ROOT.glob('environment-packages/*/package.json')):
        astronomy = json.loads(manifest.read_text(encoding='utf-8')).get('astronomy') or {}
        for key, name in astronomy.items():
            if isinstance(name, str) and f'{key}_sha256' in astronomy and Path(name).suffix in TEXT:
                assert lf_sha256(manifest.parent / name) == astronomy[f'{key}_sha256'], f'{manifest}: {key}_sha256 is not the hash of the LF file'
                checked += 1
    assert checked, 'no text file hashes found'
    return checked


def check_setup_cmd():
    first, rest = (ROOT / 'tools/lab/BASTION-Lab-Setup.cmd').read_text(encoding='utf-8').split('\n', 1)
    assert first.startswith('@chcp 65001') and 'Invoke-Expression' in first and first.rstrip().endswith('@exit /b'), first
    head = rest.split('#PSSTART#\n', 1)[0]
    assert all(line.startswith('rem ') for line in head.splitlines()), 'only comments may stand between the first line and the marker'


def check_dirty_rule():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)

        def git(*args):
            subprocess.run(['git', '-C', folder, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args], check=True, capture_output=True)
        git('init'); (root / 'a.txt').write_text('a'); git('add', '.'); git('commit', '-m', 'a')
        assert not git_state(root)['dirty']
        (root / 'lab-reports/run').mkdir(parents=True); (root / 'lab-reports/run/BUG.md').write_text('x')
        assert not git_state(root)['dirty'], 'BUG.md blocks the next run'
        (root / 'b.txt').write_text('b')
        assert git_state(root)['dirty'], 'an uncommitted file must still count as dirty'


ENSURE = ROOT / 'tools/Ensure-LabEnvironment.ps1'
# Takes the two functions out of the script by name, so that nothing else of it runs.
FETCH = r'''param($Script, $Folder)
$ErrorActionPreference = 'Stop'; $Repository = 'owner/repo'
$tree = [System.Management.Automation.Language.Parser]::ParseFile($Script, [ref]$null, [ref]$null)
foreach ($name in 'Invoke-Native', 'Get-ReleaseFile') {
    . ([scriptblock]::Create($tree.Find({ param($x) $x -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $x.Name -eq $name }, $true).Extent.Text))
}
function gh { $script:asked = "$args"; if ($content) { [System.IO.File]::WriteAllText($args[$args.IndexOf('-O') + 1], $content) }; $global:LASTEXITCODE = $exit }
$sha = '2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824'   # of "hello"
foreach ($case in @('offline', 1, 'hel'), @('wrong', 0, 'other'), @('good', 0, 'hello')) {
    $name, $exit, $content = $case; $target = Join-Path $Folder "new/$name.bin"
    $problem = Get-ReleaseFile 'tag-1' 'a.bin' $target $sha
    "$name|$([bool]$problem)|$(Test-Path -LiteralPath $target)|$asked"
}
'''


def check_lab_files():
    text = ENSURE.read_text(encoding='utf-8-sig'); total = int(re.search(r'^\$totalItems = (\d+)', text, re.M)[1])
    assert total == len(re.findall(r'^\$itemIndex\+\+', text, re.M)), 'the item count is wrong'
    files = json.loads((ROOT / 'tools/lab/lab-jobs.json').read_text(encoding='utf-8'))['files']
    assert files and all(re.fullmatch(r'[0-9a-f]{64}', f['sha256']) and f['release']['tag'] and f['release']['asset'] for f in files.values()), 'a lab file without a hash or a release'
    if os.name != 'nt':
        return 'download not tested (needs Windows PowerShell 5.1)'
    with tempfile.TemporaryDirectory() as folder:
        script = Path(folder) / 'fetch.ps1'; script.write_text(FETCH, encoding='utf-8-sig')
        out = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script), str(ENSURE), folder], capture_output=True, text=True, errors='replace', timeout=60)
        rows = [line.split('|') for line in out.stdout.splitlines() if line.count('|') == 3]
        assert [r[:3] for r in rows] == [['offline', 'True', 'False'], ['wrong', 'True', 'False'], ['good', 'False', 'True']], out.stdout + out.stderr
        assert all(r[3].startswith('release download tag-1 -R owner/repo -p a.bin') for r in rows), rows
        assert (Path(folder) / 'new/good.bin').read_text() == 'hello' and not (Path(folder) / 'new/good.bin.partial').exists()
    return 'download tested'


if __name__ == '__main__':
    print(f'text hashes checked: {check_package_hashes()}')
    check_setup_cmd()
    check_dirty_rule()
    print(f'lab files: {check_lab_files()}')
    print('PASS verify_lab_install')
