"""M07 acceptance: bundled process, relocated files and error boundaries."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from datetime import datetime, timezone


def verify(bundle, relocated, report_file):
    bundle = bundle.resolve()
    relocated = relocated.resolve()
    if relocated.exists():
        raise ValueError('Relocated output already exists; choose a new directory')
    manifest = json.loads((bundle / 'bundle-manifest.json').read_text(encoding='utf-8-sig'))
    for item in manifest['files']:
        path = (bundle / item['path']).resolve()
        if not path.is_relative_to(bundle):
            raise ValueError('Manifest path escapes bundle')
        if hashlib.sha256(path.read_bytes()).hexdigest() != item['sha256']:
            raise ValueError(f"Bundle hash mismatch: {item['path']}")
    shutil.copytree(bundle, relocated)
    # Neither external Python discovery nor caller Python environment can supply dependencies.
    environment = dict(os.environ, PATH='', PYTHONHOME='Z:/missing-runtime', PYTHONPATH='Z:/missing-packages')
    cases = []

    def run(name, folder, arguments, expected):
        result = subprocess.run([str(folder / 'runtime/python.exe'), '-B',
                                 str(folder / 'dynamics/worker.py'), *map(str, arguments)],
                                cwd=relocated, env=environment, capture_output=True, text=True,
                                encoding='utf-8', timeout=30)
        if result.returncode != expected:
            raise ValueError(f'{name}: exit {result.returncode}, expected {expected}: {result.stderr}')
        payload = json.loads(result.stdout if expected == 0 else result.stderr)
        cases.append(dict(name=name, exit_code=result.returncode, response=payload))
        return payload

    for name, folder in [('original_probe', bundle), ('relocated_probe', relocated)]:
        result = run(name, folder, ['--probe'], 0)
        if result['status'] != 'worker_ready' or not result['isolated_runtime'] or not result['propagation_available']:
            raise ValueError('Probe identity/isolation/capability mismatch')
    command = f'"{os.environ["COMSPEC"]}" /d /s /c ""{relocated / "Run-Worker.cmd"}" --probe"'
    launcher = subprocess.run(command,
                              cwd=relocated, env=environment, capture_output=True, text=True,
                              encoding='utf-8', timeout=30)
    if launcher.returncode != 0 or json.loads(launcher.stdout)['status'] != 'worker_ready':
        raise ValueError(f'Bundled launcher failed: {launcher.stderr}')
    cases.append(dict(name='relocated_cmd_launcher', exit_code=0, response=json.loads(launcher.stdout)))
    scenario_path = relocated / 'contracts/examples/scenario.json'
    output = relocated / 'initial-state.json'
    run('initial_state_exchange', relocated,
        ['--initial-state', '--scenario', scenario_path, '--output', output], 0)
    scenario = json.loads(scenario_path.read_text(encoding='utf-8-sig'))
    record = json.loads(output.read_text(encoding='utf-8'))
    if record['producer']['evidence_kind'] != 'contract_fixture' or record['timestamp_s'] != 0:
        raise ValueError('Initial state was mislabeled as propagated simulation')
    if [item['state'] for item in record['objects']] != [item['initial_state'] for item in scenario['objects']]:
        raise ValueError('Object initial-state mismatch')
    if [item['state'] for item in record['observers']] != [item['initial_state'] for item in scenario['observers']]:
        raise ValueError('Observer initial-state mismatch')
    original_hash = hashlib.sha256(output.read_bytes()).hexdigest()
    run('overwrite_rejected', relocated,
        ['--initial-state', '--scenario', scenario_path, '--output', output], 2)
    if hashlib.sha256(output.read_bytes()).hexdigest() != original_hash:
        raise ValueError('Existing output was changed')
    broken = copy.deepcopy(scenario)
    broken['model_packages'][0]['manifest'] = 'missing/model.json'
    broken_path = relocated / 'broken-scenario.json'
    broken_path.write_text(json.dumps(broken), encoding='utf-8')
    failed_output = relocated / 'must-not-exist.json'
    run('missing_model_rejected', relocated,
        ['--initial-state', '--scenario', broken_path, '--output', failed_output], 2)
    if failed_output.exists():
        raise ValueError('Invalid input created output')
    run('missing_arguments_rejected', relocated, ['--initial-state'], 2)
    run('wrong_contract_rejected', relocated,
        ['--initial-state', '--scenario', output, '--output', failed_output], 2)
    run('probe_with_inputs_rejected', relocated, ['--probe', '--scenario', scenario_path], 2)
    source = str(bundle.parents[1].parent)
    report = dict(status='passed', evidence_label='project-validated',
                  checked_at_utc=datetime.now(timezone.utc).isoformat(),
                  scope='Deployment/initial-state exchange only; propagation and second-machine acceptance remain pending',
                  bundle_manifest_sha256=hashlib.sha256((bundle/'bundle-manifest.json').read_bytes()).hexdigest(),
                  verified_file_count=len(manifest['files']),
                  isolated_environment=dict(PATH='', PYTHONHOME='missing', PYTHONPATH='missing'),
                  initial_state_matches_scenario=True, cases=cases)
    def sanitize(value):
        if isinstance(value, str):
            return value.replace(source.replace('\\', '\\\\'), '{repo}').replace(source, '{repo}')
        if isinstance(value, list):
            return [sanitize(item) for item in value]
        if isinstance(value, dict):
            return {key: sanitize(item) for key, item in value.items()}
        return value
    text = json.dumps(sanitize(report), indent=2)
    report_file.parent.mkdir(parents=True, exist_ok=True)
    report_file.write_text(text + '\n', encoding='utf-8')
    print(json.dumps(dict(status='passed', cases=len(cases), verified_files=len(manifest['files']), report=str(report_file))))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle', type=Path, required=True)
    parser.add_argument('--relocated', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    verify(args.bundle, args.relocated, args.report)
