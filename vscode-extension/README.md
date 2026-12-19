# AgentX – AI Coding Assistant (VS Code Extension)

Custom TypeScript VS Code extension connecting directly to the **AgentX** FastAPI backend (`/vscode/explain`, `/vscode/generate`, and `/vscode/fix`).

## Prerequisites

- **Visual Studio Code** `1.85.0` or newer
- **Node.js 18+** and **npm** (required to compile and package the extension)
- Running **AgentX FastAPI backend** (default: `http://localhost:8000`)

## Backend Startup

From the `AgentX/` project root:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Verify health at `http://127.0.0.1:8000/health`.

## Installation & Development

From the `vscode-extension/` directory:

```powershell
npm install
npm run compile
```

To watch for changes while developing:

```powershell
npm run watch
```

### Launch in Extension Development Host

1. Open the `vscode-extension/` folder in VS Code.
2. Press **`F5`** (uses `.vscode/launch.json` and runs `npm: compile`).
3. A new **Extension Development Host** window opens with **AgentX – AI Coding Assistant** active.

### Optional Packaging (`.vsix`)

```powershell
npm install -g @vscode/vsce
vsce package
code --install-extension agentx-vscode-0.1.0.vsix
```

## Available Commands

Open the Command Palette (`Ctrl+Shift+P`) or right-click selected code in the editor:

| Command | ID | Behavior |
| --- | --- | --- |
| **AgentX: Explain Selected Code** | `agentx.explainCode` | Sends selected code + language to `POST /vscode/explain` and displays the explanation in a Webview panel |
| **AgentX: Generate Code** | `agentx.generateCode` | Prompts for a task description and language, calls `POST /vscode/generate`, and opens results in a **new untitled tab** (never overwrites existing files) |
| **AgentX: Fix Selected Code** | `agentx.fixCode` | Sends selected code, language, and optional error details to `POST /vscode/fix`, shows root-cause explanation + side-by-side preview + native Diff View, and applies changes **only after explicit user confirmation** |

## Configuration Options

In VS Code Settings (`Ctrl+,`), search for **AgentX**:

| Setting | Default | Description |
| --- | --- | --- |
| `agentx.backendUrl` | `http://localhost:8000` | Base URL of the running AgentX FastAPI backend |
| `agentx.timeoutMs` | `60000` | Request timeout in milliseconds (`1000`–`300000`) |

No API keys or tokens are stored in the extension.

## Example Usage

1. Select a Python function and run **`AgentX: Explain Selected Code`**.
2. Run **`AgentX: Generate Code`** and enter: `"Write a Python function to find duplicate elements in a list."`
3. Select a buggy function, run **`AgentX: Fix Selected Code`**, optionally paste the traceback, review the explanation and diff, and click **Apply Suggested Fix** only if satisfied.

## Manual Testing Checklist

1. Confirm backend is running (`GET http://localhost:8000/health`).
2. Press `F5` in `vscode-extension/` to open Extension Development Host.
3. Run `AgentX: Explain Selected Code` with no selection → verify warning appears and no file is modified.
4. Select a Python function and run `AgentX: Explain Selected Code` → verify explanation panel opens.
5. Run `AgentX: Generate Code` → verify code opens in a new untitled tab (existing files untouched).
6. Select code with a syntax error and run `AgentX: Fix Selected Code` → verify review Webview and **Open Diff View**.
7. Click **Cancel** → verify source file is completely unchanged.
8. Re-run and click **Apply Suggested Fix** → confirm modal → verify only the selected snippet updates.
9. Stop the FastAPI backend and run any command → verify clear connection error message.
10. Set `agentx.backendUrl` to an invalid URL or mock server returning malformed JSON → verify clean validation error message.

## Known Limitations

- Requires **Node.js/npm** to compile TypeScript (not yet compiled on machines without Node.js).
- Live AI responses depend on the AgentX backend having a working Hugging Face Inference Provider model with available credits (or another configured OpenAI-compatible endpoint).
- Does not yet include an activity bar chat view (kept lightweight with Command Palette + editor context menu).
