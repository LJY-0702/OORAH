> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Unreal MCP connection verification

Date: 2026-10-12. Current module: Challenge.

## Result

**Project-validated:** A local PowerShell MCP client successfully initialized the running UE server at `http://127.0.0.1:8000/mcp` (HTTP 200), sent `notifications/initialized`, listed discovery tools, and called editor tools.

| Request | Observed result |
| --- | --- |
| `initialize` | HTTP 200; negotiated protocol `2025-11-25` |
| `tools/list` | `list_toolsets`, `describe_toolset`, `call_tool` |
| `list_toolsets` | 67 available toolsets |
| SceneTools `get_current_level` | `/Temp/Untitled_1` |
| SceneTools `find_actors` | 145 actor references |

The reusable client is `Simulation/tools/Invoke-UnrealMcp.ps1`. Raw successful responses are saved in `Simulation/BastionSim/Saved/Logs/mcp-*.json` (local diagnostic files).

## Cause and correction

**Source-supported:** Epic documents `/mcp` as the endpoint and Streamable HTTP as the client transport. See [Epic Unreal MCP, Configure auto-start and Debugging](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor?application_version=5.8).

**Project-validated:** An ordinary execution-shell POST failed with a socket permission denial. The same request succeeded when local network access was allowed. Earlier shell failures are therefore not evidence that UE was offline or in a separate network namespace.

**Inference:** The browser's root-path `route_handler_not_found` response and `/mcp` HTTP 405 reflect unsupported route/method requests. A browser address-bar GET is not a protocol handshake; successful POST requests above establish MCP connectivity.

The root workspace config `.codex/config.toml` and UE-generated `Simulation/BastionSim/.codex/config.toml` both contain the correct URL. The active chat has not exposed native Unreal MCP tools; verified operations use the explicit HTTP client through the shell. Native tool registration is a separate client-loading question.

## Saved operation and persistence

**Project-validated:** MCP saved `/Game/Validation/MPC_BastionFoundationValidation`; a fresh headless UE 5.8.3 process read the identical ProbeId and SHA-256 and exited 0. The interactive level remained `/Temp/Untitled_1`. Editor compilation also passed.

The first commandlet run exited 1 because AllToolsets enables GameFeatures and its GameFeatureData AssetManager scan rule was missing. Added the installed engine's suggested rule in `Config/DefaultGame.ini`; the second run passed. Raw runs are under `Saved/Logs/McpFoundation`; the tracked summary is [validation/phase1-foundation.json](../validation/phase1-foundation.json).

Next action: packaged runtime GLB/RGB/mask proof. Reproduction and limits: [DEVELOPMENT.md](DEVELOPMENT.md).
