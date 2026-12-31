> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Observer-aware sky and visual correction checkpoint

Current module: Decide. Implemented: original-epoch catalogue propagation, per-camera apparent stellar directions, actual Shipping projection calibration, geometric Sun/Moon lighting directions, historical cloud-inclusive Earth and native atmospheric limb. Missing for a precision sensor claim: absolute catalogue uncertainty propagation, radial velocity/binary-star motion, calibrated optics/radiometry and broad pixel checks. Next action: inspect the one-frame preview before generating any long clips.

## Surface visibility correction — supersedes initial daylight display settings

**Project-validated:** The original daylight EV compensation 0 made two fixed ocean patches render `(0,0,0)` while clouds remained bright. Controls at 0, +1 and +2 EV isolated this display underexposure/toe compression: +2 EV restores deep blue `(0,2,15)` / `(0,4,19)` while sampled cloud patches remain below 250/255. Current preview is `outputs/daylight-surface-star-input`, one 1024² actual Shipping frame. No Unreal rebuild was needed; the shader/runtime hash remains the previous checkpoint's.

`star_display.gain` is now **1**, with `normalization=relative_solar_v`, instead of the initial artificial gain 0. All 402 camera-visible stars enter the GLB with positive float material factors (minimum `1.04696e-7`); packed vertex colours are avoided for the weak radiance path. All 5017 catalogue directions are bitwise unchanged. Both Earth and stars pass through the same SceneCapture exposure/tonemapper. The identical geometry/material inputs at diagnostic +20 EV show 30 measured stellar peaks in the selected right-edge region while Earth blows out. The +20 control is not a training preset or a claim about an actual exposure duration.

**Source-supported:** NASA Sun Fact Sheet, David R. Williams / NSSDCA GSFC, last updated 2024-05-09, [Bulk parameters / Visual magnitude V(1,0)](https://nssdc.gsfc.nasa.gov/planetary/factsheet/sunfact.html) supplies -26.74. The existing original magnitude flux law is used relative to that solar reference and the 12-sided stellar spot solid angle. Exact usage: `adapter/environment.py::Environment.frame`, `assets/apparent_stars.py::write_star_package`. No NASA implementation copied.

**Inference:** V-band white spots and nominal solar display intensity are an approximate relative-radiance bridge, not spectral/radiometric calibration. The historical mosaic is already processed imagery, not a measured surface-albedo/BRDF map. Ocean reflection, atmosphere and camera response still need calibration before claiming equivalence with a real sensor. This correction improves the rejected view without recolouring source imagery or adding surface emission.

Current module: Decide. Missing: calibrated real-camera response and visual acceptance. Next action: inspect the corrected image (under one minute). Evidence and deterministic rejected-frame gate: `validation/surface-visibility.json`, `tools/verify_surface_visibility.py`.

## What now works

1. `scenarios/observer-aware-sky-demo.json` selects a separate Hipparcos package. `adapter/astronomy.py` encapsulates Astropy/ERFA and local DE440s; core dynamics and individual target models are unchanged. Each camera's world position/velocity, including its body offset/angular velocity, enters the transformation. Runtime downloads are disabled.
2. Original J1991.25 TT positions, proper motion, parallax and source error/correlation fields are retained. Date-dependent motion, annual/satellite aberration and solar deflection feed camera-visible circular spots. Exposure/gain can hide spots without deleting their directions. Each run stores all 5017 selected stars as float64 vectors in `environment/apparent/<observer>/<frame>/directions.npz`, with HIP IDs and file hashes in `environment.json`.
3. Sun and Moon same-time geometric vectors set light directions. The Moon's light is a nominal weak reflected-light approximation using geometric albedo 0.12, radius/distance squared and Lambert phase. At this preview's near-new-Moon phase the relative flux is `6.613534364847436e-09`; it is intentionally invisible as a daylight fill light. The untextured Moon sphere has a 1737.4 km mean radius. The solar disc comes from the native atmosphere; discs outside the camera are not forced into view.
4. `scenarios/realistic-daylight-preview.json` uses the NASA 10800×5400 October 14 2015 cloud-inclusive mosaic, lit rough surface, fixed display compensation +2 EV, native spherical scattering atmosphere and nonzero solar-relative stellar inputs. Synthetic initial conditions are rotated toward the real ephemeris Sun; the Sun direction is not faked. Clouds are historical appearance, not 2026 weather truth.
5. Necessary source/library licences, versions, wheel hashes and modifications are retained in `SOURCE_CREDITS.md`, package notices, `dependencies/astronomy.lock.json` and verbatim `dependencies/notices/astronomy`. **ESA Hipparcos is CC BY-NC 3.0 IGO: noncommercial source restriction, Credit ESA. This is not a grant for unrestricted commercial dataset use.**

## Executed evidence

| Check | Measured outcome | Scope |
|---|---|---|
| Astropy/ERFA vs independent Skyfield | Maximum **0.00049035 arcsec**, 20 stars × 3 times × 2 navigation states; gate 1 arcsec passed | Shared original catalogue and DE440s; implementation consistency, not independent absolute sky truth. `validation/astrometry.json`. |
| HYG source discrepancy, HIP 2021 | **15.14022 arcsec** at J2000 versus original Hipparcos correctly propagated | Confirms old preconverted directions cannot be precision source truth. Missing radial velocity assumed zero. |
| Actual Shipping projected spot | **0.08343 px** centroid error at 1024², 5° FOV with intentionally offset camera; gate 0.25 px passed | One HIP 2021 spot; runtime hash recorded; no calibrated noise/PSF. `validation/star-projection.json`. |
| Whole-flow integration | Two frames completed with observer-aware directions and camera-visible regenerated star packages | `outputs/observer-aware-sky-smoke`; taken before later light-update runtime rebuild. |
| Sun/Moon vs JPL Horizons UTC/ICRF/FRAME/NONE | Sun residual **0.1254 m**, Moon **2.3034 m** | Local DE440s vs Horizons DE441, different solutions. Checks date/frame/unit handling. Complete public fixtures retained. `validation/celestial-lighting.json`. |
| Final actual Shipping daytime image | One 1024² frame completed; exact mask palette passed | `outputs/realistic-daylight-preview-final/rendered/observer-1/frames/000000/rgb_000000.png`; runtime hash in lighting report. Visual surface/cloud detail and faint blue edge inspected. |

**Source-supported:** primary references and exact source locations are in `research-visual-realism.md` and package provenance. APIs support the transformations and atmosphere features.

**Inference:** Lambert reflection, circular spots, fixed display intensity/exposure and spherical atmospheric density are explicitly approximate. Good appearance does not establish sensor performance.

**Project-validated:** only the executed cases and measured numbers above. The entire sky is not certified to an absolute 1 arcsec bound. Missing radial velocities, binaries/accelerating sources and original astrometric uncertainty can dominate the tiny library disagreement. Multiplicity/error fields remain available; strict training selections must account for them. Positive-parallax selection omits some stars; Milky Way diffuse light is absent.

## Diagnoses resolved during this checkpoint

RGB previously captured in the same tick as newly spawned light rotation. The render proxy still used its earlier state, so opposite directions gave identical black Earth results. Movable lights and two frozen ticks before RGB fixed the control: original outward Earth normals now illuminate correctly. No inward-normal workaround is adopted.

Replacing the Earth texture initially omitted UVs because the existing target conversion loader intentionally drops texture coordinates unless `preserve_textures=True`. The new builder now preserves UVs.

An equatorial-radius spherical atmosphere put its scattering ground above portions of the ellipsoid/tessellated surface, making per-pixel atmospheric transmittance zero. A 6356 km scattering ground stays below the WGS84 mesh; its 60 km layer is a display approximation with latitude-dependent height/density error. **WGS84 geometry remains physical scale**. No-atmosphere and lower-radius controls isolate this cause; the mask disables atmosphere.

## Reproduce or inspect

Inspect the final PNG above first (under one minute). For a new one-frame run:

```powershell
Simulation/tools/Generate-PhysicalSequence.ps1 `
  -Scenario Simulation/scenarios/realistic-daylight-preview.json `
  -Output Simulation/outputs/new-daylight-preview
```

Dependencies can be restored into the existing project-local Python using `tools/Setup-Astronomy.ps1`; it verifies pinned wheels and performs an offline installation from the wheel cache after setup downloads. This is development setup, **not completed portable release bundling**. Package creation requires the source FITS export and derived NASA JPEG hashes recorded in the builders/evidence. `tools/create_realism_scenario.py` records the synthetic daylight placement. Existing long M16–M17 outputs are historical and have not been regenerated.
