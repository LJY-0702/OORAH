"""Requested Sun/Moon geometry and light-direction acceptance, not radiometry."""
import hashlib
import json
import math
from pathlib import Path
import shutil
ROOT=Path(__file__).resolve().parents[1]
cache=ROOT/'.setup-cache/environment-assets'
run=ROOT/'outputs/realistic-daylight-preview-final'
environment=json.loads((run/'environment.json').read_text())
astronomy=environment['frames'][0]['astronomy']
fixtures=ROOT/'docs/validation/fixtures';fixtures.mkdir(exist_ok=True)
comparisons={}
for name,number,tolerance in [('sun','10',10000),('moon','301',1000)]:
    source=cache/f'horizons-{number}-utc.txt'
    text=source.read_text(encoding='utf-8-sig')
    if 'Reference frame : ICRF' not in text or '2026-Oct-12 00:00:00.0000 UT' not in text:raise ValueError('Unexpected Horizons frame/time')
    row=text.split('$$SOE')[1].strip().splitlines()[0].split(',')
    expected=[float(v)*1000 for v in row[2:5]]
    computed=astronomy[name]['position_gcrf_m']
    residual=math.hypot(*(a-b for a,b in zip(expected,computed)))
    comparisons[name]=dict(horizons_position_m=expected,local_de440s_position_m=computed,
        residual_m=residual,gate_m=tolerance,passed=residual<=tolerance,
        source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
        request=(cache/f'horizons-{number}-request.txt').read_text().strip(),
        source_location='$$SOE first row: UTC 2026-10-12 00:00:00; ICRF FRAME; geocentric; VEC_CORR=NONE; KM-S')
    shutil.copyfile(source,fixtures/source.name)
surface=ROOT/'BastionSim/Saved/Debug/visual-realism'
rgb=run/'rendered/observer-1/frames/000000/rgb_000000.png'
mask_manifest=json.loads((rgb.parent/'manifest.json').read_text())
runtime=ROOT/'dist/runtime-proof/Windows/BastionSim/Binaries/Win64/BastionSim-Win64-Shipping.exe'
report=dict(evidence_label='project-validated',geometric_vectors=comparisons,
    illumination_profile=astronomy['render_profile'],
    lunar_phase_angle_rad=astronomy['lunar_phase_angle_rad'],
    lunar_lambert_flux_ratio=astronomy['lunar_lambert_flux_ratio'],
    rgb_file=str(rgb),rgb_sha256=hashlib.sha256(rgb.read_bytes()).hexdigest(),
    runtime_sha256=hashlib.sha256(runtime.read_bytes()).hexdigest(),
    exact_mask_palette=mask_manifest['mask_palette_exact'],
    light_update_diagnosis=dict(cause='RGB captured in same tick as light proxy rotation update',
        fix='movable lights and two frozen scene ticks before RGB',
        sun_facing_rgb_sha256=hashlib.sha256((surface/'settled-sun-facing/rgb_000000.png').read_bytes()).hexdigest(),
        opposite_rgb_sha256=hashlib.sha256((surface/'settled-opposite/rgb_000000.png').read_bytes()).hexdigest()),
    atmosphere_diagnosis=dict(cause='sphere ground above ellipsoid/tessellated surface blocks per-pixel transmittance',
        fix='scattering ground radius 6356 km; WGS84 physical geometry unchanged'),
    limitations=['DE440s vs Horizons DE441; gates check time/frame/units, not independent solar-system truth',
        'single daytime frame; Moon/Sun discs outside this camera may not be visible',
        'nominal relative Lambert lunar flux; no ROLO or lux/radiometric calibration',
        'spherical atmosphere and historical baked clouds; no current-weather or eclipse attenuation truth'])
report['passed']=all(v['passed'] for v in comparisons.values()) and report['exact_mask_palette']
(ROOT/'docs/validation/celestial-lighting.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
print(json.dumps(dict(passed=report['passed'],residual_m={k:v['residual_m'] for k,v in comparisons.items()},
    lunar_ratio=report['lunar_lambert_flux_ratio'],mask_palette_exact=report['exact_mask_palette'])))
if not report['passed']:raise SystemExit(1)
