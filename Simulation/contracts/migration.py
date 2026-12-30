"""Describe explicit legacy-proof migration requirements without inventing physics."""
import argparse
import json
from pathlib import Path

def inspect(path):
    path=Path(path)
    data=json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(data,dict) or data.get('schema_version')!=1 or 'contract' in data:
        raise ValueError('Expected legacy proof version 1, not a named physical contract')
    if 'asset' in data and 'id' in data:
        return dict(source=str(path),source_format='legacy.proof.model/1',target_contract='bastion.model/1',
                    retained_fields=['id → model_id','asset → asset.file','mesh_index','dimensions_m when present','license/provenance'],
                    required_explicit_inputs=['asset SHA-256','center-of-mass body frame and body_from_asset transform','mass and its provenance','symmetric positive-definite inertia and provenance','full license notice and dataset/redistribution permissions'],
                    automatic_conversion=False,reason='Missing mass, inertia and frame definitions cannot be inferred as measured truth')
    if 'camera' in data and 'objects' in data:
        return dict(source=str(path),source_format='legacy.proof.scene/1',target_contract='bastion.scenario/1',
                    retained_fields=['model references','stable instance IDs and required flags','camera dimensions/FOV','supplied local poses'],
                    required_explicit_inputs=['UTC epoch, FPS, duration, seed and scenario_id','GCRF origin/basis transform for local positions','world velocities and body angular velocities','Hamilton xyzw body-to-world orientation conversion','observer world state, body-to-camera mount, pointing and exposure','dynamics mode, gravity parameter and approximation record','expected model_id and full model package'],
                    automatic_conversion=False,reason='A local Euler-pose calibration scene is not a GCRF physical scenario')
    raise ValueError('Unknown legacy proof document')

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file',type=Path)
    args=parser.parse_args()
    try: print(json.dumps(inspect(args.file),indent=2))
    except (OSError,ValueError) as error: parser.exit(2,f'Migration input invalid at {args.file}: {error}\n')
