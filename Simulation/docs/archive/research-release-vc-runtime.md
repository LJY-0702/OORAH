> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Microsoft VC runtime: lab package deployment

Date: 2026-10-13. Current module: Decide. Scope: VC runtime prerequisite for Shipping executable; no system installation was performed by this research.

## Project-validated

The installed redist source directory is `C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\VC\Redist\MSVC\14.51.36231\x64\Microsoft.VC145.CRT`. It contains ten CRT DLLs, including `msvcp140.dll`, `vcruntime140.dll`, and `vcruntime140_1.dll`. CPython embedded already includes the latter two. Whether the lab computer has required central CRT versions is unknown.

## Source-supported

[Microsoft deployment methods, Local deployment](https://learn.microsoft.com/en-us/cpp/windows/choosing-a-deployment-method?view=msvc-170): copying appropriate runtime DLLs beside the executable supports non-administrator/portable applications. Microsoft prefers central redist installation for independent servicing. App-local placement is technically supported, not blanket redistribution permission.

[VS2026 REDIST list, Distributable Code / Visual C++ Runtime Files](https://learn.microsoft.com/en-us/visualstudio/releases/2026/redistribution): licensed users may distribute unmodified files under `VC\redist`, subject to governing terms; preview and `debug_nonredist` content are excluded.

[VS Community 2026 EULA, dated October 1, 2025, §8 Distributable Code](https://visualstudio.microsoft.com/wp-content/uploads/2025/10/Visual_Studio_2026-License-Community_ENU.docx): grants distribution of listed object code, requires significant application functionality, protective terms for distributors/external end users, and indemnification. It restricts unreleased components and misleading Microsoft branding. This is a conditional grant, not evidence that this project has a licensed Community product.

[VS2026 Build Tools EULA, Installation and Use Rights / Scope](https://visualstudio.microsoft.com/wp-content/uploads/2025/10/Visual_Studio_2026-License-Diagnostic_and_Build_Tools_ENU.docx): general use requires a valid underlying Visual Studio product license, with a narrow third-party OSS compilation exception. The inspected document has no standalone Distributable Code grant. [Standalone runtime EULA, Scope](https://visualstudio.microsoft.com/wp-content/uploads/2025/10/Visual-C-V14-License-Redistributable_and_Runtime_ENU.docx) grants use but restricts redistribution itself. Merely copying either EULA does not establish distribution permission.

[Microsoft supported redist downloads, Latest supported v14](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist?view=msvc-170): x64 official bootstrap URL is `https://aka.ms/vc14/vc_redist.x64.exe`; supported modern v14 runtimes serve applications built by supported v14 toolsets, with redist version at least the build-tool version. URL is rolling, so record downloaded file version/hash rather than claim a permanently pinned installer.

## Decide / inference

For the currently authorized online-first lab setup, **omit newly copied VC CRT files from the public ZIP** until their applicable distribution grant is established. Preserve CPython's existing distribution unchanged, with its notices. Detect central `msvcp140.dll`, `vcruntime140.dll`, and `vcruntime140_1.dll` plus compatible version; presence alone is not enough. Use an actual renderer launch as the final prerequisite check.

If central prerequisite is missing or too old, obtain the installer directly from Microsoft's official URL on the recipient machine. Verify `Get-AuthenticodeSignature` status `Valid`, a signer subject belonging to `Microsoft Corporation`, and the expected executable file/version; record SHA256 and signature subject. Signature validation establishes publisher/integrity, not feature completeness. Do not accept filename or certificate subject alone when signature status is invalid.

Run the verified installer only with the user's normal consent, using `/install /passive /norestart`; allow the ordinary UAC prompt, without bypass or policy changes. Microsoft documents these arguments and the non-elevated UAC prompt under [Command-line options](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files?view=msvc-170#command-line-options-for-the-redistributable-packages). Handle success `0`, restart-needed `3010`, and installer errors explicitly. Missing prerequisites remain a clear setup failure until fixed; do not silently claim generation success.

Next action: implement bounded central CRT detection and an official-installer link/action in first setup. Missing completion criterion: successful launch on the actual lab PC; local packaged smoke evidence cannot establish that.
