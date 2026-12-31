> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Free model candidates for BASTION

Current module: Decide. Missing: acquired-file inspection, license snapshot and dimension/material checks. Next action: acquire one small NASA EO-1 GLB into an isolated candidate folder after the runtime proof passes.

## Research task card

Question: which no-cost primary-source assets can represent Earth, a star background, spacecraft, asteroids and anomalous everyday objects without treating a download price as a redistribution license?

Intended use: prepare independent model/environment packages for synthetic dataset generation. Scope: a maximum of five candidate entries; formats and permissions traceable to the publisher; no asset downloads in this investigation. Stop criterion: identify at least one practical acquisition and explicitly mark categories and accuracy claims that remain unknown. Retrieved: 2026-10-12, Asia/Taipei.

## Shortlist — source-supported

| Candidate / publisher | Format and exact source | Permission evidence | Accuracy and outstanding checks |
|---|---|---|---|
| Earth surface — NASA Blue Marble: Next Generation | [Overview](https://science.nasa.gov/earth/earth-observatory/blue-marble-next-generation/) and [Base Map downloads](https://science.nasa.gov/earth/earth-observatory/blue-marble-next-generation/base-map/). Monthly raster surface maps, not a GLB Earth model. | NASA media guidelines below; credits Reto Stöckli / Robert Simmon on the overview. Preserve the selected map's exact credit and source. | 2004 monthly composites; nominal 500 m source resolution. Overview sections Enhancements and Limitations describe cloud removal, ocean/color limitations and snow/cloud ambiguity. This is not current weather, calibrated BRDF or a geometric terrain mesh. |
| Star environment — NASA SVS Deep Star Maps 2020 | [SVS ID 4851](https://svs.gsfc.nasa.gov/4851/), released 2020-09-09. Celestial `starmap_2020_4k.exr`: 4096 × 2048, 34.3 MB; higher resolutions available. | NASA media guidelines plus the page's complete credits and catalog acknowledgments. The map is a NASA visualization derived from catalogs; do not infer that every input catalog can be separately redistributed under the same terms. | Page sections coordinate mapping and file format: plate carrée, ICRF/J2000 geocentric RA/declination; half-float linear EXR. Catalog inputs include Gaia DR2, Hipparcos-2 and Tycho-2. Galactic files were corrected 2021-01-04. |
| Satellite — NASA Earth Observing-1 (EO-1) | [Asset page](https://science.nasa.gov/3d-resources/earth-observing-1-eo-1/), Model Details / Downloads. Original GLB, listed 219.32 KB, 2025-03-26. Source: NASA/Christian A. Lopez; NASA/Christopher M. Garcia. | NASA media guidelines; NASA's [3D repository README](https://github.com/nasa/NASA-3D-Resources#readme) describes its assets as without copyright and links the guidelines. Preserve contributor and asset record rather than labeling the whole NASA website CC0. | Published dimensions, body-frame origin, materials' measured optical properties and geometry-error bounds are not established by this asset page. Treat as a visualization candidate pending comparison with spacecraft references. |
| Asteroid — NASA 1999 RQ36 / Bennu visualization | [Asset page](https://science.nasa.gov/3d-resources/1999-rq36-asteroid/), Model Details / Downloads. Original GLB, listed 321.87 KB, 2025-02-21. Source: NASA/Christopher R. Meaney. | Same NASA media policy; exact model page identifies NASA contributor. Preserve asset credit. | No mesh-resolution, shape-model epoch, scale or uncertainty is given on this page. The asteroid name alone does not establish an OSIRIS-REx measured shape model. Use for a visual fixture until checked against a scientific shape product. |
| Everyday anomaly candidates — Kenney Food Kit / Racing Kit | Creator pages: [Food Kit](https://kenney.nl/assets/food-kit), [Food Kit creator listing](https://kenney-assets.itch.io/food-kit), [Racing Kit](https://kenney.nl/assets/racing-kit). Food listing gives OBJ/FBX/glTF, over 200 models, 4.3 MB ZIP. Racing page lists 110 3D files; exact contained formats not verified here. | Both creator pages identify Creative Commons CC0. Food listing explicitly allows commercial projects and says attribution is optional. CC0 allows copying, modification and redistribution as below. | Stylized game assets, not measured photogrammetry. Individual banana filename/existence and bicycle model availability are **unknown** until the archive/file list is inspected; do not report those categories as acquired or verified. Other food/vehicle objects can exercise anomalous-category packages. |

## Shared permission evidence — source-supported

[NASA Images and Media Usage Guidelines](https://www.nasa.gov/nasa-brand-center/images-and-media/), last updated 2026-08-13, exact sections NASA Images and Media Usage Guidelines, Commercial Use, Artificial Intelligence Applications. The policy includes texture maps and polygon data, generally outside US copyright, and permits factual educational/informational simulation uses subject to its conditions. Acknowledge source without suggesting NASA endorsement. Third-party material is an exception: NASA publication does not grant its rights. The current AI section excludes NASA insignia from AI imagery/training and distinguishes source disclosure from approval. Retain these conditions in candidate records; “NASA” is not a blanket CC0 license.

[CC0 1.0 Universal](https://creativecommons.org/publicdomain/zero/1.0/), exact sections No Copyright and Other Information, permits copying, modification and distribution including commercial purposes. Trademark, patent, privacy/publicity rights are unaffected; the designation does not establish accuracy or warranty. Synthetic images made from a CC0 model fit the permitted modification/use scope as an **inference**; check the creator's actual asset designation and included license file on acquisition.

## Suitability — inference

The smallest useful next acquisition is EO-1: it is already GLB and much smaller than a high-resolution sky map. Create a candidate package with the original bytes, SHA-256, source URL, retrieval date, full contributor credit, policy URL/snapshot and `accuracy_status: unverified_visualization`. Inspect material alpha modes, embedded/external texture references, logos, scale and mesh hierarchy before admitting it to the opaque package contract. In particular, remove or exclude NASA insignia from images intended for AI training rather than assuming a model's source credit overrides the policy.

Earth and stars should be environment packages, independent of target model definitions. A generated sphere with selected Blue Marble texture is a plausible initial Earth visualization; its reference radius/ellipsoid and coordinate alignment must come from a separate documented contract. A sky map represents distant angular radiance; it should not be placed as nearby target geometry or included as a foreground instance label. Finite EXR resolution and rendering exposure limit quantitative star-observation claims; catalog-based stars would be a separate later fidelity gate.

Food Kit is a practical low-cost anomaly source but does not satisfy a demand for measured banana/bicycle fidelity. The exact banana asset and a freely redistributable bicycle remain an evidence gap. Do not buy, generate a supposed accurate substitute or silently rename another shape as either category.

## Project-validated

No assets were downloaded, converted, rendered, packaged or assigned physical properties by this investigation. No model accuracy or dataset redistribution has been tested. Existing renderer proof work is tracked separately. The links and page metadata establish candidate availability, not loaded-package success.

## Acquisition gate / decision

Adapt-and-test EO-1 first; defer large Earth/star imports until external-package RGB/mask proof succeeds. Accept a candidate only after its license/provenance record, file integrity, units/body frame, opaque material contract and representative render are checked. Required model load failure must remain a failed batch. Do not claim scientifically accurate satellites or asteroids until geometry/scale tolerances are supported and checked.

Current module: Decide. Missing: EO-1 acquired-file and rights inspection. Recommended next action: acquire and record one EO-1 candidate, then inspect its embedded material/logo/scale content. Review trigger: unsupported asset rights, missing physical scale, opacity-contract violation or render mismatch.
