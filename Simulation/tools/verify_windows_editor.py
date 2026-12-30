"""Read-only proof of native project/plugin classes in a fresh Unreal process."""
import json
import os
from pathlib import Path
import unreal

report = dict(status='failed', scope='Read-only native class load; no assets modified', classes=[])
try:
    for path in ['/Script/BastionSim.BastionRunCoordinator', '/Script/glTFRuntime.glTFRuntimeAsset']:
        loaded = unreal.load_class(None, path)
        if loaded is None:
            raise RuntimeError(f'Native class unavailable: {path}')
        report['classes'].append(dict(path=path, name=loaded.get_name()))
    report['status'] = 'passed'
except Exception as error:
    report['cause'] = str(error)
finally:
    Path(os.environ['BASTION_EDITOR_POLICY_REPORT']).write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
if report['status'] != 'passed':
    raise RuntimeError(report.get('cause', 'Editor native load failed'))
