"""Publishable research ZIP: bundled tools except user-downloaded FFmpeg."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def create(bundle, archive):
    bundle = bundle.resolve()
    archive = archive.resolve()
    if archive.exists():
        raise FileExistsError(archive)
    simulation = bundle / 'Simulation'
    for name in ('portable_entry.py', 'encoder_setup.py', 'vc_runtime_setup.py'):
        shutil.copyfile(ROOT / 'adapter' / name, simulation / 'adapter' / name)
    for name in ('SOURCE_CREDITS.md', 'PORTABLE_BUNDLE.md', 'RENDERING_LIMITS.md', 'LOCAL_ALPHA.md', 'research-release-ffmpeg.md', 'research-release-vc-runtime.md'):
        shutil.copyfile(ROOT / 'docs' / name, simulation / 'docs' / name)
    shutil.copyfile(ROOT.parent / 'README.md', bundle / 'README.txt')
    sources = bundle / 'Sources'
    sources.mkdir(exist_ok=True)
    shutil.copyfile(ROOT / 'launcher/PortableLauncher.cpp', sources / 'PortableLauncher.cpp')
    settings_path = simulation / 'portable-tools.json'
    settings = json.loads(settings_path.read_text(encoding='utf-8'))
    settings['encoder_first_run_download'] = True
    settings['vc_runtime_first_run_setup'] = True
    settings_path.write_text(json.dumps(settings, indent=2) + '\n', encoding='utf-8')
    (bundle / 'Start-BASTION.cmd').write_text(
        '@echo off\ncd /d "%~dp0"\n"%~dp0BastionSim.exe" --setup\n'
        'if errorlevel 1 (echo Setup failed. See error above. & pause & exit /b 2)\n'
        'echo Setup complete. See README.txt for dataset commands.\npause\n', encoding='ascii')
    archive.parent.mkdir(parents=True, exist_ok=True)
    records = []
    temporary = archive.with_suffix(archive.suffix + '.partial')
    with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as output:
        for source in sorted(bundle.rglob('*')):
            if not source.is_file():
                continue
            relative = source.relative_to(bundle).as_posix()
            crt_names = ('concrt140.dll', 'msvcp140_1.dll', 'msvcp140_2.dll', 'msvcp140_atomic_wait.dll',
                         'msvcp140_codecvt_ids.dll', 'msvcp140.dll', 'vccorlib140.dll',
                         'vcruntime140_1.dll', 'vcruntime140_threads.dll', 'vcruntime140.dll')
            if relative.startswith('Simulation/dist/runtime-proof/Windows/BastionSim/Binaries/Win64/') and source.name in crt_names:
                continue
            if relative.endswith('.pdb') or relative.startswith('Simulation/.setup-cache/ffmpeg/') or relative in (
                    'build-launcher.cmd', 'PortableLauncher.obj', 'bundle-manifest.json'):
                continue
            digest = hashlib.sha256()
            size = 0
            with source.open('rb') as data, output.open(relative, 'w', force_zip64=True) as member:
                while block := data.read(1024 * 1024):
                    member.write(block)
                    digest.update(block)
                    size += len(block)
            records.append(dict(path=relative, bytes=size, sha256=digest.hexdigest()))
            if len(records) % 2000 == 0:
                print(json.dumps(dict(stage='archiving', files=len(records))), flush=True)
        manifest = dict(status='assembled', release_kind='research alpha',
                        encoder_binary_included=False, first_setup_requires_internet=True,
                        second_machine_validated=False, files=records)
        output.writestr('bundle-manifest.json', json.dumps(manifest, indent=2) + '\n')
    temporary.replace(archive)
    with archive.open('rb') as data:
        checksum = hashlib.file_digest(data, 'sha256').hexdigest()
    checksum_path = archive.with_suffix(archive.suffix + '.sha256')
    checksum_path.write_text(f'{checksum}  {archive.name}\n', encoding='ascii')
    report = dict(evidence_label='project-validated', scope='assembly and compilation, not lab execution',
                  archive_name=archive.name, bytes=archive.stat().st_size, sha256=checksum,
                  file_count=len(records) + 1, encoder_binary_included=False,
                  first_setup_requires_internet=True, second_machine_validated=False)
    (ROOT / 'docs/validation/release-assembly.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    create(args.bundle, args.archive)
