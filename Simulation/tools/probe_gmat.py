"""Run the upstream GMAT propagation example with an explicitly installed API.

Reference: NASA GMAT R2026a application/api/Ex_R2020a_PropagationStep.py,
D. Conway / Thinking Systems, Inc. See dependencies/gmat-reference/License.txt
and docs/SOURCE_CREDITS.md. This launcher is original BASTION glue.
"""
import argparse
import json
from pathlib import Path
import runpy
import sys
import types


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--install', required=True, type=Path)
    args = parser.parse_args()
    startup = args.install.resolve() / 'bin/api_startup_file.txt'
    if not startup.is_file():
        parser.error(f'{startup}: GMAT API not installed/configured; use the official distribution and matching Python ABI')
    sys.path.insert(0, str(startup.parent))
    import gmatpy as gmat
    gmat.Setup(str(startup))
    loader = types.ModuleType('load_gmat')
    loader.gmat = gmat
    sys.modules['load_gmat'] = loader
    examples = Path(__file__).resolve().parents[1] / 'dependencies/gmat-reference'
    sys.path.insert(0, str(examples))
    result = runpy.run_path(str(examples / 'Ex_R2020a_PropagationStep.py'))
    state = list(result['gator'].GetState())
    if len(state) < 6:
        raise RuntimeError('GMAT returned fewer than six Cartesian state components')
    # This upstream example uses EarthMJ2000Eq: do NOT relabel it GCRF.
    print(json.dumps({'status':'upstream_step_example_executed',
                      'reference_release':'R2026a', 'requested_step_s':60,
                      'frame':'EarthMJ2000Eq', 'units':['km','km/s'],
                      'state':state, 'bastion_backend_integrated':False}))


if __name__ == '__main__':
    main()
