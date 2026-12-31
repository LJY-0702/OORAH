> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Development environment inventory

- Captured: 2026-10-11; updated: 2026-10-12
- Purpose: decide whether this machine can host the Unreal Engine 5.8 development build.

## Local machine

| Item | Observed value |
|---|---|
| OS | Windows 11, version 25H2, build 26200.9457, x64 |
| CPU | AMD Ryzen AI 7 H 350 with Radeon 860M |
| System memory | 31.1 GiB total; 12.4 GiB available at capture |
| Discrete GPU | NVIDIA GeForce RTX 5060 Laptop GPU; registry reports 8.55 GB dedicated memory (about 7.96 GiB) |
| Discrete GPU driver | 32.0.16.1047; driver date 2026-05-19 |
| Integrated GPU | AMD Radeon(TM) 860M; driver 32.0.22032.6002 |
| Free storage | 285.4 GiB on C: after Build Tools installation; initial inventory recorded 350.5 GB before Unreal download began |

Windows reports an old `ProductName` string (`Windows 10 Home`) in one registry field. The `DisplayVersion` and OS build identify Windows 11 25H2; Microsoft maps build 26200 to version 25H2.

## Development tools

| Tool | Status |
|---|---|
| Git | Installed |
| Git LFS | Installed |
| Git Bash | Installed; the initial hook scripts pass `bash -n` |
| Node.js | Installed |
| Epic Games Launcher | Installed; version 20.3.4 |
| Unreal Engine | UE 5.8.3 (build `58210709`) installed under `C:\Program Files\Epic Games\UE_5.8`; Editor initialization completed earlier. Blank C++ project generated at `Simulation/BastionSim`; C++ Editor target now builds successfully. MCP initialization, asset saving, and fresh-process persistence are project-validated |
| Visual Studio / MSVC | Visual Studio Build Tools 2026 18.10.3 installed; MSVC toolset 14.51.36231, compiler 19.51.36260.0, MSBuild 18.10.1.42706, and Windows SDK 10.0.26100.0 are present. Microsoft .NET Framework 4.8 Developer Pack SDK and targeting pack are installed |
| Python | Not found in PATH; project-local CPython 3.13.16 embeddable runtime is unpacked under ignored `.setup-cache` |
| Basilisk | `bsk==2.12.0` is installed in the local runtime, but importing it is blocked by Windows Code Integrity policy `VerifiedAndReputableDesktop` (Event 3077) at `_messagingSupport.pyd` |
| FFmpeg | Not found; select an LGPL-compatible build before including it in a distributable package |
| `winget` | Not installed |
| Docker / Podman | Not found; not required by the first-release runtime decision |
| GitHub CLI | Not installed; Git Credential Manager OAuth is authenticated and `origin` points to `https://github.com/LJY-0702/BASTION.git`; `codex/phase-1-foundation` tracks its pushed upstream |

## Evidence labels

### Latest execution update — project-validated, 2026-10-12

The pinned glTFRuntime plugin and BASTION Editor/Shipping targets compile. Full Shipping cook/package completed in 13 minutes 16 seconds; code-only rebuild/package measured 75–112 seconds. Shipping external GLB, frozen RGB/mask, required/optional failures and exit status pass. Mask pixels have zero mismatches against independent geometric visibility. Earlier all-background and exit-status failures were fixed and retained in history. See [runtime proof](RUNTIME_PROOF.md).

At 02:28:01 local time, Code Integrity Operational Event 3077 blocked `Binaries/Win64/UnrealEditor-BastionSim.dll` loaded by `UnrealEditor-Cmd.exe`; GetLastError was 4551, policy ID `{0283ac0f-fff1-49ae-ada1-8a933130cad6}`. The event says the DLL did not meet Enterprise signing requirements or violated policy; the policy owner is not established here. A temporary data-only project using Epic's built-in modules successfully inspected the saved label material. It did not load the blocked project DLL or change enforcement. Earlier foundation evidence does not establish that the new DLL can load.

### Source-supported

- Epic's UE 5.8 hardware page recommends Windows 11, 32 GB system memory, a DirectX 12-compatible GPU with current drivers, and 8 GB or more graphics memory: [Hardware and Software Specifications for Unreal Engine](https://dev.epicgames.com/documentation/en-us/unreal-engine/hardware-and-software-specifications-for-unreal-engine).
- Epic's UE 5.8 release notes list Visual Studio 2026 as recommended and Visual Studio 2022 17.14 or newer as minimum for Windows: [Unreal Engine 5.8 Release Notes](https://dev.epicgames.com/documentation/unreal-engine/unreal-engine-5-8-release-notes).
- Epic's UE 5.8 release notes specify MSVC 14.50 recommended / 14.38 minimum and Windows SDK 10.0.26100.0 default / 10.0.22621.0 minimum; the installed toolset and SDK meet those stated versions: [Unreal Engine 5.8 Release Notes](https://dev.epicgames.com/documentation/unreal-engine/unreal-engine-5-8-release-notes).
- Basilisk 2.12.0 publishes a Windows x64 `cp39-abi3` wheel (SHA-256 `4e1d27a830e11a24e6ba5eab49ef63382de135e5fbbadf37ee6ef2a3236615cd`), compatible with CPython 3.13's stable ABI: [bsk 2.12.0 files](https://pypi.org/project/bsk/2.12.0/#files).
- Microsoft's documented MSVC setup uses the Visual Studio Installer's **Desktop development with C++** workload: [Install the Microsoft C++ Build Tools](https://learn.microsoft.com/en-us/cpp/overview/acquire-msvc?view=msvc-170).
- Microsoft's Build Tools component catalog lists `Microsoft.Net.Component.4.8.SDK` and `Microsoft.Net.Component.4.8.TargetingPack`; the .NET Framework 4.8 Developer Pack was installed to satisfy the UnrealBuildTool prerequisite: [Visual Studio Build Tools workload and component IDs](https://learn.microsoft.com/en-us/visualstudio/install/workload-component-id-vs-build-tools?view=visualstudio).
- Microsoft documents Code Integrity event 3077 as the main block event for enforced App Control policies; event 3033 may accompany it: [Understanding App Control event IDs](https://learn.microsoft.com/en-us/windows/security/application-security/application-control/app-control-for-business/operations/event-id-explanations).
- Microsoft documents that Smart App Control blocks unsigned or invalidly signed applications when its safety service cannot confidently allow them: [Smart App Control FAQ](https://support.microsoft.com/en-us/windows/security/threat-malware-protection/smart-app-control-frequently-asked-questions). The local 3077 record names `VerifiedAndReputableDesktop`; this inventory does not independently identify the Windows feature or policy owner behind it.
- FFmpeg's official page links to Windows builds from gyan.dev and BtbN; gyan.dev states its builds are GPLv3, while BtbN publishes separate LGPL variants: [FFmpeg downloads](https://www.ffmpeg.org/download.html), [BtbN build variants](https://github.com/BtbN/FFmpeg-Builds#targets-variants-and-addins).
- FFmpeg's project states its default license is LGPL and explains that enabled GPL components change the FFmpeg build to GPL: [FFmpeg legal considerations](https://www.ffmpeg.org/legal.html).
- Microsoft identifies OS build 26200 as Windows 11 version 25H2: [Windows 11 release information](https://learn.microsoft.com/en-us/windows/release-health/windows11-release-information).

### Inference

This machine appears to meet Epic's recommended memory, OS, and graphics-memory figures closely enough to continue UE 5.8 feasibility work. The .NET Framework 4.8 Developer Pack resolved the initial `SwarmInterface` prerequisite failure, and the C++ Editor target now builds. Earlier MCP startup/persistence passed; the latest static Shipping render proof above now passes. An LGPL-compatible FFmpeg distribution is preferable for the planned portable package; its exact artifact and compliance files still need to be selected and pinned. The Code Integrity block makes the selected Basilisk runtime unusable in this local Python process under the current enforced policy. Fresh Unreal project Editor DLL loading is also blocked as recorded above; the Shipping executable runs. The registry inventory does not confirm whether the installed NVIDIA driver is the latest stable release, thermal limits, sustained VRAM availability, shader compile performance, or Shipping-build reliability.

### Project-validated

The OS, memory, GPU model, driver strings, initial disk space, Epic Games Launcher executable version, and Epic install manifests were read locally on the captured date. A later check read 294.9 GiB free while the UE download was active; the latest recorded check reads 285.4 GiB after Build Tools installation. The full Python installer hash and Visual Studio bootstrapper Authenticode signature were verified; Visual Studio Build Tools 2026 18.10.3 is installed, `vswhere` reports a complete instance, the MSVC 14.51.36231 compiler executable runs and reports version 19.51.36260.0, MSBuild reports 18.10.1.42706, and Windows SDK 10.0.26100.0 is present. The Microsoft .NET Framework 4.8 Developer Pack was installed; registry checks confirmed the SDK and targeting-pack locations. On 2026-10-12, the UE install manifest and `Build.version` confirmed UE 5.8.3 build `58210709`; an earlier Editor log completed initialization. The Blank C++ project at `Simulation/BastionSim` was generated with `ModelContextProtocol` and `AllToolsets` enabled in its descriptor. `Saved/Logs/phase1-build.log` ends with `Result: Succeeded` for the C++ Editor target. Later shell-launched Editor attempts in this session did not yield an observable Editor process, project log, or listener on port 8000; the launch cause is unknown. Subsequent MCP initialization and saved-asset persistence passed historically; the latest Shipping render proof is recorded above. See DEVELOPMENT.md and validation/phase1-foundation.json. The embeddable Python 3.13.16 runtime and `bsk==2.12.0` wheel were downloaded into the ignored setup cache. Windows Code Integrity Operational Event 3077 on 2026-10-11 10:15 local time names the attempted load of `Basilisk/architecture/messaging/_messagingSupport.pyd`, policy `VerifiedAndReputableDesktop`, policy ID `27555.1000.240208`, and a block.
