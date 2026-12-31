> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Windows native-code blocks: diagnosis and prevention

Date: 2026-10-13. Current module: Decide. Completed: user switched SAC off and actual dependency/project/plugin loads passed. Missing: future binary-specific checks and complete release portability. Next action: resume M11–M13 with early runtime gates.

## After the user's setting change

[windows-after-sac-off.json](../validation/windows-after-sac-off.json) confirms SAC state 0; worker, FFmpeg, ffprobe and Basilisk messaging import all exit 0. Defender service, antivirus and real-time protection remain enabled. [windows-editor-after-sac-off.json](../validation/windows-editor-after-sac-off.json) proves native `/Script/BastionSim.BastionRunCoordinator` and `/Script/glTFRuntime.glTFRuntimeAsset` classes loaded in a fresh Editor commandlet; exit code 0. The caller remains non-administrator, confirming these loads did not need administrator elevation once this policy barrier was removed.

The first broad Editor probe timed out at 60 seconds; a smaller probe loaded the classes but omitted GameFeatures, causing an AssetManager class ensure and exit 1. Enabling GameFeatures for the probe resolved that independent harness configuration error. No project/scene asset changes were made; the automatically generated local AndroidFileServer token was removed after verifying the remaining config matched Git. The final probe preserves raw logs only under ignored Saved/Debug.

Repeatable Editor load gate: `Simulation/tools/Verify-WindowsEditor.ps1`. It enables PythonScriptPlugin/GameFeatures and disables AllToolsets/ModelContextProtocol/ModelingToolsEditorMode only for this process. Arguments are supported by installed UE 5.8.3 `Runtime/Projects/Private/PluginManager.cpp`, EnablePlugins parsing at line 1546 and DisablePlugins at line 1587. This is a native DLL/class gate, not full interactive Editor/MCP/render acceptance.

Basilisk was originally selected for its reusable spacecraft dynamics modules. Its hybrid Python/native implementation caused the observed SAC PYD rejection; rejection is not proof of malware. The current tested BASTION worker remains the v0.2.0 standard-library implementation from ADR-0002. Restored Basilisk import does not automatically switch backend or validate a Basilisk scenario/adapter.

## Evidence before the setting change (retained history)

[windows-runtime-preflight.json](../validation/windows-runtime-preflight.json) captures SAC state 1 (enforcement) and current process Windows administrator=false. Domain-joined=false was separately observed, which does not exclude every enterprise management mechanism. `CiTool -lp -json` returned access denied; full policy inventory remains unknown.

Historical Basilisk, Editor DLL, FFmpeg shared DLL and ffprobe blocks all identify `VerifiedAndReputableDesktop`, policy GUID `{0283ac0f-fff1-49ae-ada1-8a933130cad6}`, Event 3077. Microsoft's testing guide and current state identify SAC enforcement, rather than independent compilation errors in every component.

Today, worker/static FFmpeg/ffprobe probes pass. Basilisk import fails later at `_ArrayMotorTorqueMsgPayload.pyd`, with a fresh 3077. Earlier `_messagingSupport.pyd` failure is historical. Current Editor DLL is unsigned and differs in hash from the previously blocked build; Editor was not launched in this round, so its current status is unverified.

The same unsigned FFmpeg/ffprobe artifacts have both historical blocks and successful current execution. **Inference:** reputation/allowance state can change; this investigation does not isolate why these verdicts changed. Unsigned is a risk signal, not proof that a file will be blocked. A trusted host does not automatically authorize its native dependencies.

## Choices

| Choice | Effect / permissions / limits |
|---|---|
| Personal development machine: supported SAC Off setting | Most direct way to remove this particular reputation/signature enforcement from iterative unsigned C++/PYD development. Affects the whole machine, not only BASTION; retain Defender antivirus. Needs user approval for the broad security change, and local UI may require authorized admin/UAC. Other policies may still block code. |
| Keep SAC: publicly trusted signing for required native files | Microsoft recommends trusted-provider signing. DLL/PYD/EXE dependencies need coverage; signing only the main EXE is insufficient. Certificate procurement/build signing add work. Local self-signing is not a consumer SAC exception. |
| Managed enterprise development policy | Requires administrator/IT policy authority and suitable base/supplemental design. This is distinct from built-in SAC, which has no single-app allow exception. |
| Keep SAC and known-compatible current dependencies | Current pure-Python worker/static FFmpeg work. This reduces native surface, but cannot guarantee new Editor DLLs or future dependencies will load. |

Administrator execution, Codex sandbox approval, Defender folder exclusion, redownload/rebuild, file rename/move and Unblock-File are not Code Integrity allow rules. Unblock-File removes Zone.Identifier; it does not create a trusted signer. File access and policy rejection are different issues.

Microsoft's current FAQ and March 2026 KB5079391 support toggling SAC without clean installation on eligible updated Windows. This build 26200.9457 is newer than the announcement build; local rollout/UI availability remains to be confirmed. The older universal “must reinstall to turn it back on” advice is outdated for eligible systems. Use supported Windows Security settings, not registry/policy-file edits.

## Repeatable early gate

```powershell
# Normal current-runtime checks; no compile/download/security change:
.\Simulation\tools\Check-WindowsRuntime.ps1
# One diagnostic pass on historical dependencies when needed:
.\Simulation\tools\Check-WindowsRuntime.ps1 -ProbeLegacy
```

Each selected probe has a 15 s timeout, records hash/signature/output and captures project-related 3077 events. Normal checks cover worker/FFmpeg; legacy diagnosis adds Basilisk/ffprobe. Failed/missing selected probes cause nonzero exit. Editor is explicitly unprobed, never falsely marked passed. This gate is a development prerequisite; it is not injected into every old build wrapper and cannot predict binaries not yet built or every delayed DLL load.

After one confirmed policy rejection, stop identical install/build attempts. Resolve setting/signing choice or adopt a known-compatible implementation, then repeat the same small **actual native load** before spending time on a long render. Each new binary hash needs a new probe.

## Evidence labels

**Source-supported:** Microsoft-authored [research cards W01–W08](research-windows-code-integrity.md), exact sections/versions and links. No Microsoft policy templates/code copied.

**Project-validated:** current read-only state, project event policy GUIDs and actual probes in the report. No security setting changed.

**Inference:** an explicit supported development SAC choice should remove this observed class of interruption; current Editor/native-load verification is still required afterward. No universal future-execution guarantee is claimed.
