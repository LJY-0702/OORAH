"""Physical truth worker; explicit initial state or GMAT/RK4 sequence export."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import platform
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from contracts.validate import ContractError, read, validate, validate_sequence
from dynamics.sequence import propagate

VERSION = '0.3.0'


def initial_state(scenario):
    """Copy configured states without integration or inferred physical values."""
    return dict(contract='bastion.worldstate', schema_version=1,
                scenario_id=scenario['scenario_id'], epoch_utc=scenario['epoch_utc'],
                frame_index=0, timestamp_s=0.0, fps=scenario['fps'], world_frame='GCRF',
                dynamics=copy.deepcopy(scenario['dynamics']),
                producer=dict(name='bastion-stdlib-worker', version=VERSION,
                              evidence_kind='contract_fixture'),
                objects=[dict(instance_id=item['instance_id'], exists=True,
                              state=copy.deepcopy(item['initial_state']))
                         for item in scenario['objects']],
                observers=[dict(observer_id=item['observer_id'],
                                state=copy.deepcopy(item['initial_state']))
                           for item in scenario['observers']])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--probe', action='store_true')
    mode.add_argument('--initial-state', action='store_true',
                      help='Export only t=0; does not generate a propagated sequence')
    mode.add_argument('--generate', action='store_true', help='Generate complete physical WorldState JSONL')
    parser.add_argument('--scenario', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    try:
        if args.probe:
            if args.scenario or args.output:
                raise ContractError('arguments', '--probe does not accept scenario/output')
            print(json.dumps(dict(status='worker_ready', worker_version=VERSION,
                                  backend='scenario_selected_GMAT_or_RK4', python=platform.python_version(),
                                  isolated_runtime=bool(sys.flags.isolated),
                                  propagation_available=True,
                                  capabilities=['contract_validation', 'initial_state_export', 'two_body_torque_free_RK4', 'GMAT_PrinceDormand78_orbit_with_RK4_attitude'],
                                  network_required=False)))
            return 0
        if args.scenario is None or args.output is None:
            raise ContractError('arguments', '--initial-state/--generate requires --scenario and --output')
        scenario = read(args.scenario)
        if not isinstance(scenario, dict) or scenario.get('contract') != 'bastion.scenario':
            raise ContractError(args.scenario, 'Expected bastion.scenario')
        validate(scenario, args.scenario, args.scenario.parent, check_files=True)
        if args.output.exists():
            raise FileExistsError(f'Output already exists: {args.output}')
        if args.generate:
            records = propagate(scenario, args.scenario, VERSION)
            validate_sequence(records, scenario)
            encoded = ''.join(json.dumps(record, allow_nan=False, separators=(',', ':'))+'\n' for record in records)
        else:
            record = initial_state(scenario)
            validate(record, 'initial_state')
            encoded = json.dumps(record, indent=2, allow_nan=False) + '\n'
        # Exclusive creation: an existing output is never replaced.
        with args.output.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(encoded)
        print(json.dumps(dict(status='worldstate_exported' if args.generate else 'initial_state_exported', propagated=args.generate,
                              records=len(records) if args.generate else 1,
                              output=str(args.output),
                              sha256=hashlib.sha256(encoded.encode()).hexdigest())))
        return 0
    except ContractError as error:
        print(json.dumps(error.detail), file=sys.stderr)
    except (RuntimeError, ImportError) as error:
        print(json.dumps(dict(code='dynamics_backend_error', location=str(args.scenario), cause=str(error),
                              fix='Run Setup-Gmat.ps1 and use the matching Python ABI; no silent fallback.')), file=sys.stderr)
    except (OSError, ValueError, OverflowError, ZeroDivisionError) as error:
        print(json.dumps(dict(code='worker_io_error', location=str(args.output or args.scenario),
                              cause=str(error), fix='Use valid readable inputs and a new writable output file.')),
              file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())
