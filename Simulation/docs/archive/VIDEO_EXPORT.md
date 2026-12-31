> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# M01–M02: H.264 preview export

Current module: Decide. Missing: none for the three-frame preview milestone.
Next action: M03, visible bounding boxes and camera metadata.

## What now works

`Replay-Sequence.ps1` defaults to PNG/mask/truth plus `preview.mp4`. Encoding and decoding validation finish before root status becomes success. `-FramesOnly` preserves development frame-only replay. No Unreal rebuild was needed.

```powershell
.\Simulation\tools\Setup-VideoEncoder.ps1
.\Simulation\tools\Replay-Sequence.ps1
```

The setup script reads `dependencies/ffmpeg.lock.json`, downloads a fixed upstream archive, verifies its SHA-256, extracts into ignored setup-cache and checks the executable hash. It does not change Windows application-control policy. The local cache is a development dependency, not the finished portable release.

Override `-FFmpeg` to use an explicit executable. FPS is inferred from uniform sample timestamps; `-Fps` must agree with them. One sample defaults to 30 FPS unless specified. Nonuniform timing is rejected with a location/error; variable-rate preview is outside this milestone. Current three samples at 0, 0.5 and 1 second produce 2 FPS and a 1.5-second video, with the final frame displayed for one frame period.

## Evidence labels

**Source-supported:** BtbN's [variant description](https://github.com/BtbN/FFmpeg-Builds#targets-variants-and-addins) distinguishes LGPL from GPL-only codec libraries and shared/static packaging. FFmpeg's [framehash documentation](https://ffmpeg.org/ffmpeg-formats.html#framehash) describes decoded per-frame timing/checksum output. [FFmpeg legal guidance](https://ffmpeg.org/legal.html) describes license and source obligations. These do not establish BASTION's complete release compliance or cross-machine operation.

**Project-validated:** Archive `ffmpeg-N-127032-g6ae491a26c-win64-lgpl.zip`, release `autobuild-2026-09-30-13-08`, verified SHA-256 in the lock. Executable reports FFmpeg `N-127032-g6ae491a26c-20260930`, LGPL 3 or later, no enabled GPL/nonfree build flags. `h264_mf` software mode successfully encoded the three samples. Full strict decode found H.264, 512×512, three frames with PTS 0/0.5/1 seconds and 0.5-second durations. Distinct decoded frame hashes and video SHA-256 are in [validation/mp4-export.json](../validation/mp4-export.json).

The original shared build could launch but its unsigned `avutil-61.dll` was blocked by enforced Code Integrity Event 3077. The upstream static `ffmpeg.exe` runs under the unchanged policy; `ffprobe.exe` is blocked. We use FFmpeg's strict decode/framehash output to check count, dimensions, timing and codec. No disabled policy, renamed binary or modified executable was used. The earlier blocked verification produced a failed root manifest even though PNGs existed; final integrated replay succeeds.

**Inference:** Media Foundation software H.264 is a Windows portability candidate. A second-machine test remains necessary. Pinning LGPL and copying the upstream license are development preparation; M21 must assemble exact corresponding source/build/dependency notices before distributing binaries.

## Output and failure behavior

`preview.pending.mp4` is encoded without overwriting files, fully decoded with `-xerror -err_detect explode`, then renamed to `preview.mp4`. `video-framehash.txt` and `video-decode.log` preserve the observation. Manifest stores encoder/version/hash, rational FPS, duration, decoded dimensions, per-frame timestamps and decoded hashes. MP4 is lossy preview; original PNGs remain the image source.

Missing tools fail before rendering. Encoder startup, timeout, invalid output, wrong count/timing/dimensions or decode failure makes root status failed and the CLI returns 2. Frame/truth files may remain for diagnosis; their presence does not override failed root status. Existing videos and run directories are refused.

No orbital motion, full annotations, multiple observers, production 300-frame workload, portable launcher or second-machine proof is established here. Original samples remain supplied poses; M03 follows next.
