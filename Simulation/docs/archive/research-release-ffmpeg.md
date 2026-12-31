> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# FFmpeg redistribution decision for the Windows lab release

Date: 2026-10-13. Current module: Decide. Scope: the pinned BtbN standalone executable, not all BASTION release licenses. This is an engineering compliance assessment, not a legal guarantee.

## Frame

Question: can the existing FFmpeg executable accompany a single GitHub download that works offline on a lab PC? Stop when the required source/build materials are identified and a bounded release path is available.

## Project-validated

- `dependencies/ffmpeg.lock.json` pins BtbN tag `autobuild-2026-09-30-13-08`, FFmpeg `6ae491a26c`, archive SHA256 `c73ad424c5f9d94dd48815b4d3531e57130cb9f5c3dc8f21f4aa4e1fdb0658e3`, executable SHA256 `ee76bd5b4525289768485bd2db25993046c24127b3a9a332b02d2aca72377f59`.
- `docs/validation/windows-current-runtime.json` records `--enable-version3`, no `--enable-gpl`, and many enabled external libraries. `replay/video.py:19` calls the executable through subprocess; line 60 selects `h264_mf`, hardware encoding disabled. BASTION does not link libav libraries.
- Local upstream ZIP inspection found `LICENSE.txt` but no `.c`, `.o`, `.a`, build script, or corresponding-source archive. The license begins LGPL version 3. No separate GPLv3 text was found by this archive-name inspection.
- GitHub release API inspection on this date lists 49 assets: binary packages and a checksum file; no corresponding-source asset. [Exact release API](https://api.github.com/repos/BtbN/FFmpeg-Builds/releases/tags/autobuild-2026-09-30-13-08). The automatic GitHub source ZIP is the build-script repository, not the sources of every linked library.

## Source-supported: applicable obligations

[LGPLv3, opening paragraph, definitions §0, and §4(a–e)](https://raw.githubusercontent.com/FFmpeg/FFmpeg/master/COPYING.LGPLv3): it incorporates GPLv3. For a linked Combined Work, preserve notices and both license texts. Section 4(d)(0) permits source **or** object application code sufficient to recombine with a modified library; 4(d)(1) instead permits a suitable replaceable shared-library mechanism. Thus object files are not universally mandatory when complete usable source supplies the recombination route. These clauses concern the application actually linked with the library, not automatically a separate subprocess caller.

[GPLv3 §1, §5 aggregate paragraph, §6(d)](https://raw.githubusercontent.com/FFmpeg/FFmpeg/master/COPYING.GPLv3): Corresponding Source includes source and scripts needed to generate, install, run, and modify; standard system libraries and general unmodified tools are excluded. Network binary distribution needs equivalent source access, with clear nearby directions. Another server is allowed, but the distributor remains responsible for availability. Independent works in an aggregate do not automatically acquire the covered work's license.

[FFmpeg legal page, License Compliance Checklist items 1–8 and 17](https://ffmpeg.org/legal.html): its recommended route uses dynamic linking, exact matching sources, modifications, configure/build explanations, and an archive; external LGPL libraries also need attention. This checklist expressly addresses library linking and is one route, not the complete license text. FFmpeg's generic LGPLv2.1 wording does not override this binary's version3 selection.

## Source-supported: upstream build provenance

[BtbN README, Package List / variants / retention](https://github.com/BtbN/FFmpeg-Builds): `lgpl` excludes GPL-only dependencies; `lgpl-shared` changes libav packaging. Included dependencies are described in `scripts.d`; month-end builds are retained two years, daily builds fourteen days.

[Pinned release, Windows x86_64 master table](https://github.com/BtbN/FFmpeg-Builds/releases/tag/autobuild-2026-09-30-13-08): static LGPL is `6ae491a26c`, but shared LGPL on this date is `e0c94b2d1c`; substituting shared changes the executable pin. Release points to BtbN commit `6c9aec5`.

[BtbN build.sh, lines 20–45 and 60–75](https://raw.githubusercontent.com/BtbN/FFmpeg-Builds/master/build.sh): clones FFmpeg, configures from image/variant variables, builds, packages prefix plus license, then deletes build workspace. This currently browsed master file explains the mechanism; it is not proof of exact historical dependency revisions. Historical recipe anchor: [BtbN release commit](https://github.com/BtbN/FFmpeg-Builds/tree/6c9aec5). Exact FFmpeg source anchor: [6ae491a26c](https://github.com/FFmpeg/FFmpeg/tree/6ae491a26c).

## Inference: materials needed before bundling this binary

1. Exact FFmpeg source, all upstream/downstream patches, complete configure arguments, BtbN recipe revision, and compiler/toolchain instructions.
2. Exact sources and patches for linked non-system dependencies, each required license/notice, and build ordering/options sufficient to rebuild and replace LGPL portions.
3. Both LGPLv3 and GPLv3 texts, prominent attribution, and an adjacent release link to an accessible corresponding-source bundle. A generic FFmpeg repository link alone omits statically linked dependencies.
4. A demonstrated rebuilding/recombining route for the executable. Full usable source can replace relink object files; BASTION source/object files are not required merely because BASTION launches an independent CLI. This separation is an assessment of the inspected architecture, not an adjudicated legal finding.
5. If bundling shared instead, sources and dependency notices remain necessary; replacing DLLs is simpler for libav, but third-party libraries statically embedded in those DLLs still require analysis. Old SAC blocking history also means compatibility cannot be presumed.

## Decide

**Defer redistribution of the present large BtbN binary until its complete matching source/dependency closure is obtained.** No finding here says redistribution is prohibited; the completion evidence is missing.

Preferred offline route: build a minimal standalone FFmpeg for required PNG/concat input, software `h264_mf`, MP4 output, and validation decoding; disable unnecessary external dependencies, GPL, and nonfree components. Publish exact source, any patches, configure/build script, compiler version, notices, and license texts beside the executable. Include rebuild instructions permitting modification. This reduces the source closure without changing the subprocess boundary. Availability of a Windows compiler and all needed codec features is still unknown; validate a real encode/decode before adopting it.

Alternative: exact upstream first-run download, hash verification, and preservation of its notices. This avoids BASTION hosting that binary but requires internet on first setup and **does not satisfy the prior offline single-package requirement** without a changed user requirement. Do not silently adopt it.

Current module: Decide. User decision (2026-10-13): first setup may download pinned FFmpeg from upstream; offline generation afterward. Adopt the alternative with explicit user authorization. Missing: GitHub ZIP upload and second-machine/offline execution evidence. Next action: publish a ZIP excluding the FFmpeg binary, with pinned download/hash verification and preserved credits. A future fully offline-first binary release still needs corresponding source closure.
