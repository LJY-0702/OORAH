> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# M14–M15 model asset evidence

Checked: 2026-10-13. Current module: Decide. Missing criterion: import selected files and retain exact source bytes/hash, package notice, conversion changes and dimensions. Recommended next action: download Landsat 7, Bennu and Kenney Food Kit; inspect geometry and make independent packages.

## Scope and stopping criterion

Find small, account-free assets with first-party provenance, usable for a synthetic dataset and a redistributed asset package. Source availability does not demonstrate physical accuracy. This note records candidates, not completed imports.

## source-supported

NASA repository revision: `11ebb4ee043715aefbba6aeec8a61746fad67fa7`, obtained through the [official GitHub commit API](https://api.github.com/repos/nasa/NASA-3D-Resources/commits/master). Its recursive tree provides file byte sizes and blob IDs. Its [README](https://github.com/nasa/NASA-3D-Resources/blob/11ebb4ee043715aefbba6aeec8a61746fad67fa7/README.md) calls the resources free and without copyright; [meta.json](https://github.com/nasa/NASA-3D-Resources/blob/11ebb4ee043715aefbba6aeec8a61746fad67fa7/meta.json) separately lists NASA Open Source Agreement 1.3. Do not relabel these assets CC0 or MIT. Preserve both metadata and the applicable NASA media guideline notice; NASA media use rules are the first-party basis for polygon/texture use.

| Candidate | Exact first-party file | Credit and evidence | Format / bytes |
|---|---|---|---|
| Landsat 7 | [Pinned GLB](https://raw.githubusercontent.com/nasa/NASA-3D-Resources/11ebb4ee043715aefbba6aeec8a61746fad67fa7/3D%20Models/Landsat%207/Landsat%207.glb) | NASA/Christopher M. Garcia, [model page](https://science.nasa.gov/3d-resources/landsat-7/), Details → Source. Blob `a72c72214d3c0b9c701be1569c1251797f47575c`. | GLB / 160156 |
| Asteroid 101955 Bennu | [Pinned STL](https://raw.githubusercontent.com/nasa/NASA-3D-Resources/11ebb4ee043715aefbba6aeec8a61746fad67fa7/3D%20Printing/Asteroid%20101955%20Bennu/Asteroid%20101955%20Bennu.stl) | NASA/Michael C. Nolan; author appears in the [official page](https://science.nasa.gov/3d-resources/asteroid-101955-bennu/) structured metadata `keywords`. Blob `ff4aab9bcf602ed1c2423c1c2aaa6c333fa918dd`. | STL / 2457684 |
| Banana, Food Kit 2.0 | [Official ZIP](https://kenney.nl/media/pages/assets/food-kit/83086fa91c-1719418518/kenney_food-kit.zip) | Kenney. [Official asset page](https://kenney.nl/assets/food-kit), License → CC0; Updates → 2.0. [Author's itch page](https://kenney-assets.itch.io/food-kit) describes OBJ, FBX and glTF and explicitly permits commercial projects. | ZIP ~4.3 MB; archive member and hash still to inspect |

The NASA [3D hub](https://science.nasa.gov/3d-resources/) explicitly offers free download/use and directs users to [Images and Media Usage Guidelines](https://www.nasa.gov/nasa-brand-center/images-and-media/). Exact sections: NASA Images and Media Usage Guidelines; NON-COMMERCIAL USE; COMMERCIAL USE; Artificial Intelligence (AI) Applications. These cover polygon data and texture maps, acknowledgement, third-party exceptions and no endorsement. The AI section prohibits NASA Meatball, Worm logotype and Seal appearing in AI generated imagery or AI training tools. It permits factual source disclosure without implied NASA review/permission. Remove logos from training assets; do not describe model outputs as NASA outputs. Mark synthetic output as BASTION-generated.

Kenney's CC0 link points to [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/). Credit is not mandated by the author but is required by this project's user instruction. Preserve author, asset name, version, source URL, original member path and conversion operations.

## inference

Landsat 7's small GLB is the cheapest satellite import candidate; GLB may still have multiple nodes, transforms, textures or materials requiring baking/flattening to the renderer's restricted static mesh format. Bennu's triangle STL can be converted using pure Python struct parsing and a GLB writer; this does not require Blender or another dynamics backend. Give converted geometry explicit package scale and use no NASA logo texture.

The printable Bennu shape must not be claimed as a small physical meteorite. If resized into a metre-scale Earth-orbit object, name it a **synthetic asteroid-shaped object**, record the shape source and synthetic scale/orbit separately. Likewise NASA visualization meshes are not a source for center of mass, mass, inertia, material reflectance or current orbital state. Model dimensions computed from normalized vertices are project choices until tied to published dimensions. Banana is a stylized anomaly, not a physically measured banana.

## project-validated

Only first-party URL, repository revision, tree size, author page/metadata and license links were inspected here. No asset bytes, geometry, texture/logo content, import compatibility or render accuracy have been validated by this note. NASA `meta.json` versus media guidelines remains an explicit record, not an invented per-file SPDX grant. Archive hashes must be calculated on download, not copied from unrelated mirrors. No bicycle is needed when the allowed anomalous-object category is satisfied by a banana.

## Landsat 7 dimensional evidence and scale choice

**source-supported:** [USGS Landsat 7](https://www.usgs.gov/landsat-missions/landsat-7?items_per_page=6&page=0), section **Landsat 7 Spacecraft Facts**, gives approximate mass **2200 kg**, length **4.3 m**, diameter **2.8 m**. The page does not explicitly define whether the published length/diameter describe bus-only, bus plus instrument, stowed envelope, or deployed envelope. They must not be presented as the complete deployed solar span. [NASA's Landsat 7/EO-1 comparison](https://airbornescience.nasa.gov/sge/landsat/l7eo1.html), table row **Mass**, independently gives 2200 kg. Both are nominal historical spacecraft values, not mass measured at the synthetic scene epoch.

**source-supported:** [NASA Landsat 7 Handbook](https://landsat.gsfc.nasa.gov/wp-content/uploads/2016/08/Landsat7_Handbook.pdf), **2.1 Overview**, describes four solar panels, each **74 inches by 89.3 inches**: 1.8796 m by 2.26822 m. It also gives approximately **4632 lb at launch** (~2101 kg), differing from USGS's rounded value. These sources describe different nominal/rounded mass figures; retain 2200 kg as a source-based nominal assumption rather than measured in-scene mass. [Daniel Helfrich, Landsat 7 Solar Array Testing Experiences](https://ntrs.nasa.gov/citations/20000054272), Figure 1 in the paper, depicts the deployed array, spacecraft and axes. The panel dimensions alone do not establish complete deployed span including yoke/hinges; do not multiply four panel widths and claim that as whole-spacecraft measured extent.

**inference / recommended implementation:** The NASA visualization GLB has no verified mapping from mesh coordinates to physical metres in the evidence inspected here. Bake node transforms first. If a main-body axis and mesh subset can be unambiguously identified, a uniform scale fitted to its 4.3 m nominal length is an **estimated** mapping requiring explicit identification of that subset and axis. If it cannot, use an explicit synthetic overall extent (for example 10 m along the baked geometry's longest axis) and mark `dimensions_m` provenance **estimated** or **synthetic_assumption**, with source text stating it is a visualization scale choice, not a USGS measurement. Record all three actual resulting AABB extents and the uniform scale factor; avoid nonuniform scaling that distorts spacecraft shape. A box inertia derived from that AABB and nominal 2200 kg is an **estimated uniform-box inertia**, never authentic Landsat inertia. The geometry center is an assumed COM, also not measured.

**project-validated:** No mesh/body axis fit is certified by this research. The importing code must record its baked AABB, normalization and COM assumption. Removing all NASA texture images and replacing them with plain PBR colors avoids including texture logos; geometry itself still requires inspection for logo-shaped geometry. Source credit must say the visual geometry was modified and material/scale/COM/inertia were project assumptions.
