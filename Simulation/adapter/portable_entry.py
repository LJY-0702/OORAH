"""Single portable entry; resolve bundled tools beside this module."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description='BASTION offline dataset generator')
    parser.add_argument('--scenario', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--setup', action='store_true', help='Download the pinned encoder once; subsequent runs can be offline')
    parser.add_argument('--observer', action='append')
    parser.add_argument('--timeout', type=float, default=1800)
    args = parser.parse_args()
    if not args.setup and (args.scenario is None or args.output is None):
        parser.error('Use --setup, or provide both --scenario and --output')
    try:
        from adapter.physical_replay import generate
        settings = json.loads((ROOT / 'portable-tools.json').read_text(encoding='utf-8'))
        if settings.get('vc_runtime_first_run_setup'):
            from adapter.vc_runtime_setup import ensure_vc_runtime
            ensure_vc_runtime(ROOT)
        paths = {}
        for name in ('runtime', 'ffmpeg'):
            relative = Path(settings[name])
            candidate = (ROOT / relative).resolve()
            if relative.is_absolute() or not candidate.is_relative_to(ROOT):
                raise ValueError(f'{name}: bundle tool path must remain inside bundle')
            paths[name] = candidate
        if settings.get('encoder_first_run_download'):
            from adapter.encoder_setup import ensure_encoder
            ensure_encoder(ROOT, paths['ffmpeg'])
        if args.setup:
            print(json.dumps(dict(status='setup_completed', offline_ready=True)))
            return 0
        result = generate(args.scenario.resolve(), args.observer, paths['runtime'],
                          paths['ffmpeg'], args.output.resolve(), args.timeout)
        print(json.dumps(dict(status=result['status'], output=str(args.output.resolve()),
                              frames=result['actual_frames_by_observer'])))
        return 0
    except Exception as error:
        detail = getattr(error, 'detail', dict(code='portable_generation_failed',
                     location=str(ROOT), cause=str(error)))
        print(json.dumps(detail), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
