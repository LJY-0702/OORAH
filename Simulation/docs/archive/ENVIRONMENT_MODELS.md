> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# M14–M15: physical Earth, traceable sky and external target packages

Updated: 2026-10-13. Current module: Decide.

Historical Checkpoint C report. M16–M17 are now complete; see [SYNCHRONIZED_OBSERVERS.md](SYNCHRONIZED_OBSERVERS.md) and [NEXT_MILESTONES.md](NEXT_MILESTONES.md) for current progress. Remaining milestone statements below describe this checkpoint's original scope.

## Reproduce the bounded demonstration

From the BASTION root, with the existing development Python, FFmpeg and Shipping runtime:

```powershell
.\Simulation\tools\Generate-PhysicalSequence.ps1 -Scenario .\Simulation\scenarios\earth-model-demo.json
```

The output is 2 seconds, 30 FPS, 60 frozen 512×512 frames for one moving observer, plus MP4, visible masks, physical truth/labels, asset provenance and source notices. This is Checkpoint C; the three-observer, 300-frame scenarios and portable release remain M16–M24.

Source packages are committed. Only rebuilding assets from their pinned upstream originals needs `Setup-EnvironmentAssets.ps1`, the existing development NumPy 2.4.6 installation and the pinned DracoPy decoder; ordinary dataset generation does not download anything or decode Draco.

## Independent packages and scene configuration

| Package | Content | Physical meaning / limitation |
|---|---|---|
| `environment-packages/wgs84-earth` | Original WGS84 geodetic tessellation, unchanged NASA Blue Marble 2002 JPEG | a=6378137 m, b=6356752.314245179 m. 512 longitude ×256 latitude segments, conservative combined chord error ~240.14 m plus float storage/renderer precision. Unlit historical mosaic; no atmosphere, terrain or day/night illumination. |
| `environment-packages/hyg-starfield` | HYG 4.1 mag≤6 subset excluding Sun, 5070 named/identified catalogue rows and inward quads | Fixed J2000 directions; observer-centered 100 Mm render shell eliminates observer-position parallax. No proper motion, aberration, sensor PSF or calibrated magnitude-to-pixel flux. |
| `model-packages/nasa-landsat7` | NASA/Christopher M. Garcia visual geometry | Fit longest selected body/body2 span to nominal 4.3 m. Resulting deployed AABB is not a measured spacecraft envelope; nominal mass 2200 kg, assumed COM and uniform-box inertia. |
| `model-packages/nasa-bennu-shaped` | NASA/Michael C. Nolan Bennu shape | Synthetic 2.5 m longest span and 5000 kg; not real Bennu dimensions, mass or orbit. |
| `model-packages/kenney-banana` | Kenney Food Kit 2.0 stylized textured banana | Synthetic 0.25 m longest span, 0.12 kg, assumed COM and estimated inertia. |

`scenario.environment` references Earth/sky packages independently of target `model_packages`, placements, epoch and camera. `adapter/environment.py` owns orientation, source validation, package copying and frame conversion. The C++ coordinator only accepts generic `backgrounds` and a light direction; it has no Landsat/Bennu/banana/Earth implementation. Backgrounds use label 0 and participate in depth, while positive labels map to stable global target IDs. A required background loading failure fails the frame and batch.

ERA is independently implemented from the IAU formula. Metadata explicitly records UTC≈UT1, CIRS≈GCRF and missing EOP/polar motion/precession/nutation. Earth center remains world origin; rendering subtracts the observer origin and performs the existing metre-to-centimetre conversion once. No miniature-Earth rescaling is used.

## Focused evidence and limits

**Source-supported:** exact source/version/location/notice records are in [SOURCE_CREDITS.md](../SOURCE_CREDITS.md), [Earth/sky research](research-earth-starfield.md), [target research](research-environment-assets.md) and the pinned asset lock. NASA originals and agreement are retained with each target. Kenney is CC0; HYG-derived catalogue/geometry and demonstration RGB/MP4 conservatively use CC BY-SA 4.0. This is not complete executable-release clearance.

**Inference:** named NASA visualization models are useful recognizable geometry; they do not supply authentic COM, reflectance, mass at epoch, inertia or orbital state. Unlit Earth display and fixed lighting/exposure are geometric demonstration choices, unsuitable for precision radiometric or star-tracker calibration.

**Project-validated:** [environment-models.json](../validation/environment-models.json) inspects actual stored Earth vertices and star directions and runs a depth control pair in Shipping. A normal metre-scale far-side satellite would be subpixel, so the control uses an original synthetic 100 km cube: the same projected object must be visible with Earth removed and have zero visible pixels with Earth present. Both observations retain `exists=true` and the same identity. This fixture is not included among the demonstration targets. No old SAC, full orbit or pixel-by-pixel cube acceptance was rerun.

Final demonstration: `outputs/earth-model-demo-checkpoint-c/rendered/observer-1/preview.mp4`; representative RGB `frames/000030/rgb_000000.png`. All 60 RGB/mask/label frames and the MP4 decode/count check passed. Shipping replay took 77.677 seconds on this development machine. This is one measured run, not a production throughput promise. Source notices can be refreshed without rerendering pixel artifacts.

The GLB vertex error is a storage measurement, not a centimetre bound on the tessellated Earth, ECEF/GCRF alignment or GPU rendering. Star coordinate checks do not establish pixel flux accuracy. Three-dimensional truth, range, relative position/velocity, range rate and orientation stay available for hidden targets; visibility cause classification remains a later milestone.

## Process review and changes made

1. Confirmed policy blocks previously triggered repeated build/install retries. Stop repeating an identical policy-blocked action and collect one discriminating observation.
2. Preparing credits after rendering forced a repeated video generation. Finalize package notices/output copying before the final clip; a notice-only correction can be copied without rerendering pixels.
3. Several progress documents retained obsolete pending statements. Use NEXT_MILESTONES plus this checkpoint report as current references; update the status page once per milestone.
4. Earth diagnosis used single-frame controls rather than repeated full clips. Two explicit exposure-setting builds produced identical images and wasted about 3 minutes; inspect the renderer's state/actual exposure path before more parameter changes. White-versus-textured geometry isolated loading from appearance, and engine source inspection identified capture-state handling.
5. Validate only new geometry, sky and Earth depth behavior, then generate one final clip and record one coherent Git change. Avoid introducing a general importer, GUI or new dynamics engine for this checkpoint.

Missing for the complete initial product: M16–M20 synchronized multi-observer videos and five full-size scenarios, followed by M21–M24 packaging/second-machine evidence. Recommended next action: group M16–M17 into one goal for synchronized observers and rotating/crossing target sequences.
