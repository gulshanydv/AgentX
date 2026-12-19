/**
 * CSP-hardened HTML Webview renderers for AgentX VS Code panels.
 * All dynamic strings from LLM responses or user code are HTML-escaped.
 */

import * as crypto from "crypto";

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function createNonce(): string {
  return crypto.randomBytes(16).toString("base64");
}

function baseStyles(): string {
  return `
    body {
      font-family: var(--vscode-font-family, sans-serif);
      color: var(--vscode-editor-foreground);
      background-color: var(--vscode-editor-background);
      padding: 16px 20px;
      line-height: 1.55;
    }
    h1 {
      font-size: 1.35rem;
      margin: 0 0 8px 0;
    }
    h2 {
      font-size: 1.05rem;
      margin: 18px 0 6px 0;
    }
    .meta {
      font-size: 0.85rem;
      color: var(--vscode-descriptionForeground);
      margin-bottom: 14px;
    }
    .badge {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 4px;
      background: var(--vscode-badge-background);
      color: var(--vscode-badge-foreground);
      font-size: 0.8rem;
      margin-right: 6px;
    }
    .card {
      border: 1px solid var(--vscode-panel-border, #333);
      border-radius: 6px;
      padding: 12px 14px;
      background: var(--vscode-editorWidget-background);
      white-space: pre-wrap;
    }
    pre {
      overflow-x: auto;
      padding: 12px;
      border-radius: 6px;
      border: 1px solid var(--vscode-panel-border, #333);
      background: var(--vscode-textCodeBlock-background);
      font-family: var(--vscode-editor-font-family, monospace);
      font-size: var(--vscode-editor-font-size, 13px);
      white-space: pre;
    }
    .grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 12px;
    }
    @media (max-width: 780px) {
      .grid {
        grid-template-columns: 1fr;
      }
    }
    .actions {
      margin-top: 16px;
      display: flex;
      gap: 10px;
    }
    button {
      padding: 7px 14px;
      border: none;
      border-radius: 4px;
      cursor: pointer;
      font-weight: 600;
    }
    button.primary {
      background: var(--vscode-button-background);
      color: var(--vscode-button-foreground);
    }
    button.secondary {
      background: var(--vscode-button-secondaryBackground);
      color: var(--vscode-button-secondaryForeground);
    }
  `;
}

export function buildExplainWebviewHtml(params: {
  language: string;
  model: string;
  code: string;
  explanation: string;
}): string {
  const nonce = createNonce();
  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'nonce-${nonce}';" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>AgentX Explanation</title>
  <style nonce="${nonce}">${baseStyles()}</style>
</head>
<body>
  <h1>AgentX: Code Explanation</h1>
  <div class="meta">
    <span class="badge">${escapeHtml(params.language)}</span>
    Model: <code>${escapeHtml(params.model)}</code>
  </div>
  <h2>Explanation</h2>
  <div class="card">${escapeHtml(params.explanation)}</div>
  <h2>Selected Code</h2>
  <pre><code>${escapeHtml(params.code)}</code></pre>
</body>
</html>`;
}

export function buildFixReviewWebviewHtml(params: {
  language: string;
  model: string;
  originalCode: string;
  fixedCode: string;
  explanation: string;
}): string {
  const nonce = createNonce();
  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}';" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>AgentX Fix Review</title>
  <style nonce="${nonce}">${baseStyles()}</style>
</head>
<body>
  <h1>AgentX: Suggested Fix Review</h1>
  <div class="meta">
    <span class="badge">${escapeHtml(params.language)}</span>
    Model: <code>${escapeHtml(params.model)}</code>
  </div>
  <h2>Root Cause &amp; Explanation</h2>
  <div class="card">${escapeHtml(params.explanation)}</div>
  <div class="grid">
    <div>
      <h2>Original Code</h2>
      <pre><code>${escapeHtml(params.originalCode)}</code></pre>
    </div>
    <div>
      <h2>Suggested Corrected Code</h2>
      <pre><code>${escapeHtml(params.fixedCode)}</code></pre>
    </div>
  </div>
  <div class="actions">
    <button class="primary" id="applyBtn" type="button">Apply Suggested Fix</button>
    <button class="secondary" id="diffBtn" type="button">Open Diff View</button>
    <button class="secondary" id="cancelBtn" type="button">Cancel</button>
  </div>
  <script nonce="${nonce}">
    const vscode = acquireVsCodeApi();
    document.getElementById("applyBtn").addEventListener("click", () => {
      vscode.postMessage({ type: "apply" });
    });
    document.getElementById("diffBtn").addEventListener("click", () => {
      vscode.postMessage({ type: "diff" });
    });
    document.getElementById("cancelBtn").addEventListener("click", () => {
      vscode.postMessage({ type: "cancel" });
    });
  </script>
</body>
</html>`;
}
