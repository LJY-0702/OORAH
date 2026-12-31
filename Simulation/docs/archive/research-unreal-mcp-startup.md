> 歷史／專題證據：不是現行工作計畫。當時的待辦與狀態僅供追溯；現行要求依根目錄 01／02／03 三份文件。

# Unreal Engine MCP startup: evidence and next action

**Latest validation (2026-10-12):** MCP initialization and actual editor calls now succeed through the local HTTP client. The server reports 67 toolsets; the current level is `/Temp/Untitled_1` with 145 actors. Earlier shell connection failures were caused by socket permissions and should not be interpreted as a separate network namespace. See [current connection verification](mcp-connection-verification.md); historical observations below predate that verification. A saved validation asset and fresh-process persistence check have now passed; see validation/phase1-foundation.json.

**Date:** 2026-10-12
**Current module:** Evidence
**Decision target:** Start the Unreal Engine 5.8 MCP server for `Simulation/BastionSim`, connect a local MCP client, and complete one saved project operation for the phase-1 gate.

## Research task card

- **Question:** What is the documented way to start Unreal MCP in UE 5.8, and how can the project distinguish a running server from a working client connection?
- **Intended use:** Finish the BASTION phase-1 foundation gate without exposing the experimental MCP server outside this PC.
- **Known facts:** The project descriptor enables `ModelContextProtocol` and `AllToolsets`; the C++ Editor target has built successfully.
- **Scope:** Epic's UE 5.8 guide and the installed UE 5.8.3 plugin source. This note does not assess remote hosting or other engine versions.
- **Stop evidence:** The startup command and endpoint are source-backed; the project validation criterion is a successful MCP request and one saved operation, not merely a listening port.

## Evidence cards

### E1 — Enable the plugins and start the server

- **Source-supported:** Epic says to enable **Unreal MCP** and **All Toolsets** in Edit → Plugins; Toolset Registry is enabled as a dependency. The Editor Preferences path is **General → Model Context Protocol**. Auto-start binds to `http://127.0.0.1:8000/mcp` by default. On-demand startup uses `ModelContextProtocol.StartServer` in the Editor console; an optional port can follow the command.
- **Exact source location:** [Epic UE 5.8 Unreal MCP guide, “Enable the plugins” and “Configure auto-start,” lines 37–49](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor?application_version=5.8).
- **Local source cross-check:** `C:\Program Files\Epic Games\UE_5.8\Engine\Plugins\Experimental\ModelContextProtocol\Source\ModelContextProtocol\Private\ModelContextProtocolModule.cpp` registers `ModelContextProtocol.StartServer`; `Source\ModelContextProtocolEngine\Private\ModelContextProtocolSettings.cpp` checks `-ModelContextProtocolStartServer`; defaults are in `Source\ModelContextProtocol\Public\ModelContextProtocol.h`.
- **Conditions and limits:** UE 5.8 marks the feature Experimental. The server runs inside the Editor process. The command-line flags are `-ModelContextProtocolStartServer` and `-ModelContextProtocolPort=N`.

### E2 — Connect a client

- **Source-supported:** Epic's generated config points to the same HTTP URL. The console command `ModelContextProtocol.GenerateClientConfig Codex` is supported; the supported client names also include `ClaudeCode`, `Cursor`, `VSCode`, `Gemini`, and `All`. Epic says JSON configs merge entries, while Codex's TOML config is write-once and will not overwrite an existing file.
- **Exact source location:** [Epic guide, “Generate a client config” and “Connect from your AI agent of Choice,” lines 50–99](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor?application_version=5.8).
- **Transport:** Epic directs MCP Inspector to use `http://127.0.0.1:8000/mcp` with **Streamable HTTP**, and lists `stdio` and WebSocket as unsupported.
- **Exact source location:** [Epic guide, “Debugging” and “Limitations and Known Issues,” lines 246–280](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor?application_version=5.8).
- **Local source cross-check:** `Source\ModelContextProtocolEngine\Private\ModelContextProtocolClientConfig.cpp` implements Codex config generation; `Source\ModelContextProtocol\Private\ModelContextProtocolServer.cpp` handles requests on the configured `/mcp` route.

### E3 — Safety and request behavior

- **Source-supported:** The default server is loopback-only, has no authentication layer, and is not designed for remote use. Tool calls are serialized on Unreal's game thread, so clients should not overlap calls. Default tool-search mode exposes `list_toolsets`, `describe_toolset`, and `call_tool` discovery tools.
- **Exact source location:** [Epic guide, overview lines 20–23, configuration lines 216–237, and limitations lines 271–280](https://dev.epicgames.com/documentation/unreal-engine/unreal-mcp-in-unreal-editor?application_version=5.8).
- **Implication:** Keep the listener on `127.0.0.1`; issue MCP operations sequentially. Do not expose this unauthenticated experimental endpoint to another machine.

## Reconstructable startup sequence

1. Open `Simulation/BastionSim/BastionSim.uproject` in Unreal Editor.
2. Confirm **Unreal MCP** and **All Toolsets** are enabled; restart if Unreal requests it.
3. Open the Editor console with the backtick key and enter `ModelContextProtocol.StartServer`.
4. Confirm the Output Log reports the server starting on port 8000. The endpoint should be `http://127.0.0.1:8000/mcp`.
5. To configure a Codex CLI client, enter `ModelContextProtocol.GenerateClientConfig Codex`; inspect the generated project `.codex/config.toml` before relying on it, because Epic says an existing Codex TOML file is not overwritten.
6. Connect and discover tools, then run one harmless project operation and save the result in the project. MCP availability alone does not satisfy the phase-1 gate.

## Historical challenge (before successful HTTP verification)

- **Claim:** The documented command-line flag should start MCP when the project Editor starts.
- **Evidence measures it directly?:** Epic documents the flag and the local settings code recognizes it; neither fact proves this project Editor process started or accepted a client request.
- **Cheapest discriminating check:** Start the project Editor, check its Output Log and the loopback listener, then issue a single MCP discovery request.
- **Observed result on this machine:** `BastionSim.uproject` enables both plugins and the build log ends with `Result: Succeeded`. The user opened the project in Unreal Editor and entered `ModelContextProtocol.StartServer`. `Saved/Logs/BastionSim.log` records the command, `Starting MCP server on port 8000`, `Created new HttpListener on 127.0.0.1:8000`, and `All listeners started` (2026-10-12 01:00:35 Asia/Taipei). A separate execution-shell TCP probe still returned `False` and showed no listener; that result conflicts with the Editor log and does not establish reachability from the user's desktop browser. No MCP client request or saved MCP operation has been verified.
- **Unknown:** Why the execution-shell TCP probe cannot see the listener recorded in the Editor log, and whether the browser used for the refused connection shares the Editor's loopback network. Epic's startup steps are validated; client connectivity and a saved operation remain unvalidated.

## Decision record

- **Choice:** Use the on-demand Editor console command for this phase-1 check. It avoids making MCP start on every project launch while still following Epic's documented path.
- **Success measure:** One successful client discovery/request and one saved benign project change, followed by checking that the change persists after reopening.
- **Review trigger:** If the Editor console does not show the server start message or the client cannot connect to `127.0.0.1:8000/mcp`, inspect the Editor Output Log and plugin enablement before changing ports or project settings.
- **Recommended next action:** Open the project in Unreal Editor, enter `ModelContextProtocol.StartServer`, and report whether the Output Log says it started on port 8000.

## Historical evidence status

- **Source-supported:** Startup command, defaults, client-config command, transport, loopback behavior, and serialized tool calls are documented by Epic and cross-checked against installed UE 5.8.3 plugin source.
- **Inference:** The shell-launched Editor issue may be an app/session visibility limitation; current evidence does not establish a root cause.
- **Project-validated:** Plugin entries are enabled in `Simulation/BastionSim/BastionSim.uproject`; the Editor module build succeeded. MCP server startup, client connection, tool discovery, and a saved project operation remain unverified.

## Current research router

**Current module:** Decide. **Already complete:** Source-backed startup instructions, successful protocol requests, saved validation asset, and fresh-process disk readback. **Missing:** Packaged runtime rendering evidence. **Next action:** Minimal external GLB/RGB/instance-mask proof. **Recommended tool:** Unreal runtime adapter. **Expected artifact:** Packaged executable and synchronized sample outputs.

Current evidence supersedes the historical observations above; see [connection verification](mcp-connection-verification.md) and [validation summary](../validation/phase1-foundation.json).
