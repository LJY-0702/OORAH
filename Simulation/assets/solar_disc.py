"""Original unit sphere for a geometric Solar disc proxy; no third-party mesh."""
import hashlib
import json
import math
from pathlib import Path
from assets.glb import write, flat_material

NOMINAL_SOLAR_RADIUS_M = 6.957e8
SOURCE = 'https://www.iau.org/common/Uploaded%20files/IAUGA2015-Resolution-B3-recommended-nominal-conversion.pdf'


def create_solar_disc(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    p, n, indices = [], [], []
    rows, columns = 24, 48
    for y in range(rows + 1):
        latitude = -math.pi/2 + math.pi*y/rows
        for x in range(columns + 1):
            longitude = math.tau*x/columns
            vertex = [math.cos(latitude)*math.cos(longitude), math.cos(latitude)*math.sin(longitude), math.sin(latitude)]
            p.append(vertex); n.append(vertex)
    for y in range(rows):
        for x in range(columns):
            a = y*(columns+1)+x; b = a+1; c = a+columns+1; d = c+1
            if y > 0:
                indices.extend([a, b, c])
            if y < rows-1:
                indices.extend([b, d, c])
    write(folder/'model.glb', [dict(positions=p, normals=n, indices=indices, material=flat_material([1, 1, .98], True))])
    manifest = dict(schema_version=1, id='nominal-solar-disc', asset='model.glb', mesh_index=0,
                    license='LicenseRef-BASTION-Generated', provenance=SOURCE,
                    asset_sha256=hashlib.sha256((folder/'model.glb').read_bytes()).hexdigest(),
                    body_from_asset=dict(translation_m=[0,0,0], quaternion_xyzw=[0,0,0,1]))
    (folder/'package.json').write_text(json.dumps(manifest, indent=2)+'\n', encoding='utf-8')
    (folder/'LICENSE.txt').write_text('Original BASTION procedural geometry, no external mesh or texture.\n'
        'IAU 2015 Resolution B3 nominal Solar radius 6.957e8 m is a conversion constant, not a measured photospheric radius.\n'
        + SOURCE + '\nUnlit disc appearance is uncalibrated. It does not provide the directional sunlight.\n', encoding='utf-8')
    return manifest
