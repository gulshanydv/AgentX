/**
 * AgentX – AI Coding Assistant VS Code Extension (Phase 8).
 *
 * Commands:
 * - AgentX: Explain Selected Code (`agentx.explainCode`)
 * - AgentX: Generate Code (`agentx.generateCode`)
 * - AgentX: Fix Selected Code (`agentx.fixCode`)
 */

import * as vscode from "vscode";
import { AgentXApiClient, AgentXApiError } from "./apiClient";
import { buildExplainWebviewHtml, buildFixReviewWebviewHtml } from "./webview";

const DIFF_SCHEME = "agentx-fix-preview";

class FixPreviewContentProvider implements vscode.TextDocumentContentProvider {
  private readonly contents = new Map<string, string>();
  private readonly onDidChangeEmitter = new vscode.EventEmitter<vscode.Uri>();
  public readonly onDidChange = this.onDidChangeEmitter.event;

  setContent(uri: vscode.Uri, content: string): void {
    this.contents.set(uri.toString(), content);
    this.onDidChangeEmitter.fire(uri);
  }

  deleteContent(uri: vscode.Uri): void {
    this.contents.delete(uri.toString());
  }

  provideTextDocumentContent(uri: vscode.Uri): string {
    return this.contents.get(uri.toString()) ?? "";
  }
}

function getApiClient(): AgentXApiClient {
  const config = vscode.workspace.getConfiguration("agentx");
  const backendUrl = config.get<string>("backendUrl", "http://localhost:8000");
  const timeoutMs = config.get<number>("timeoutMs", 60000);
  return new AgentXApiClient(backendUrl, timeoutMs);
}

function getActiveSelection(): {
  editor: vscode.TextEditor;
  selection: vscode.Selection;
  text: string;
  language: string;
} | null {
  const editor = vscode.window.activeTextEditor;
  if (!editor) {
    vscode.window.showWarningMessage("AgentX: Open a file and select code first.");
    return null;
  }
  const selection = editor.selection;
  const text = editor.document.getText(selection);
  if (selection.isEmpty || text.trim().length === 0) {
    vscode.window.showWarningMessage("AgentX: Select non-empty code before running this command.");
    return null;
  }
  return {
    editor,
    selection,
    text,
    language: editor.document.languageId || "plaintext",
  };
}

function handleCommandError(action: string, error: unknown): void {
  if (error instanceof AgentXApiError) {
    vscode.window.showErrorMessage(`AgentX (${action}): ${error.message}`);
    return;
  }
  const detail = error instanceof Error ? error.message : String(error);
  vscode.window.showErrorMessage(`AgentX (${action}) failed: ${detail}`);
}

export function activate(context: vscode.ExtensionContext): void {
  const diffProvider = new FixPreviewContentProvider();
  context.subscriptions.push(
    vscode.workspace.registerTextDocumentContentProvider(DIFF_SCHEME, diffProvider)
  );

  // Feature A: Explain Selected Code
  const explainCmd = vscode.commands.registerCommand("agentx.explainCode", async () => {
    const active = getActiveSelection();
    if (!active) {
      return;
    }

    try {
      const client = getApiClient();
      const result = await vscode.window.withProgress(
        {
          location: vscode.ProgressLocation.Notification,
          title: "AgentX: Explaining selected code...",
          cancellable: false,
        },
        () => client.explainCode(active.text, active.language)
      );

      const panel = vscode.window.createWebviewPanel(
        "agentxExplain",
        `AgentX: Explain (${result.language})`,
        vscode.ViewColumn.Beside,
        { enableScripts: false }
      );
      panel.webview.html = buildExplainWebviewHtml({
        language: result.language,
        model: result.model,
        code: active.text,
        explanation: result.explanation,
      });
    } catch (error) {
      handleCommandError("Explain Selected Code", error);
    }
  });

  // Feature B: Generate Code (always opens a new untitled tab; never overwrites files)
  const generateCmd = vscode.commands.registerCommand("agentx.generateCode", async () => {
    const description = await vscode.window.showInputBox({
      prompt: "Describe the code you want AgentX to generate",
      placeHolder: "e.g., Write a Python function to find duplicate elements in a list.",
      ignoreFocusOut: true,
      validateInput: (value) =>
        value.trim().length === 0 ? "Please enter a non-empty description." : undefined,
    });
    if (!description) {
      return;
    }

    const defaultLanguage = vscode.window.activeTextEditor?.document.languageId || "python";
    const language = await vscode.window.showInputBox({
      prompt: "Target programming language",
      value: defaultLanguage,
      ignoreFocusOut: true,
      validateInput: (value) =>
        value.trim().length === 0 ? "Language must not be empty." : undefined,
    });
    if (!language) {
      return;
    }

    try {
      const client = getApiClient();
      const result = await vscode.window.withProgress(
        {
          location: vscode.ProgressLocation.Notification,
          title: `AgentX: Generating ${language} code...`,
          cancellable: false,
        },
        () => client.generateCode(description.trim(), language.trim())
      );

      const doc = await vscode.workspace.openTextDocument({
        content: result.code,
        language: result.language,
      });
      await vscode.window.showTextDocument(doc, vscode.ViewColumn.Beside);
    } catch (error) {
      handleCommandError("Generate Code", error);
    }
  });

  // Feature C: Fix Selected Code (review + explicit user approval before modifying files)
  const fixCmd = vscode.commands.registerCommand("agentx.fixCode", async () => {
    const active = getActiveSelection();
    if (!active) {
      return;
    }

    const errorDetails = await vscode.window.showInputBox({
      prompt: "Optional: paste an error message, traceback, or describe the bug",
      placeHolder: "Leave empty to let AgentX inspect the selected code directly",
      ignoreFocusOut: true,
    });
    // Undefined means user pressed Escape to cancel.
    if (errorDetails === undefined) {
      return;
    }

    const targetUri = active.editor.document.uri;
    const targetSelection = active.selection;
    const originalSnapshot = active.text;

    try {
      const client = getApiClient();
      const result = await vscode.window.withProgress(
        {
          location: vscode.ProgressLocation.Notification,
          title: "AgentX: Analyzing and fixing selected code...",
          cancellable: false,
        },
        () => client.fixCode(originalSnapshot, active.language, errorDetails)
      );

      const panel = vscode.window.createWebviewPanel(
        "agentxFixReview",
        `AgentX: Fix Review (${result.language})`,
        vscode.ViewColumn.Beside,
        { enableScripts: true }
      );
      panel.webview.html = buildFixReviewWebviewHtml({
        language: result.language,
        model: result.model,
        originalCode: result.original_code,
        fixedCode: result.fixed_code,
        explanation: result.explanation,
      });

      const id = Date.now().toString();
      const originalUri = vscode.Uri.parse(`${DIFF_SCHEME}:/original-${id}.${result.language}`);
      const fixedUri = vscode.Uri.parse(`${DIFF_SCHEME}:/fixed-${id}.${result.language}`);
      diffProvider.setContent(originalUri, result.original_code);
      diffProvider.setContent(fixedUri, result.fixed_code);

      panel.onDidDispose(() => {
        diffProvider.deleteContent(originalUri);
        diffProvider.deleteContent(fixedUri);
      });

      panel.webview.onDidReceiveMessage(async (message: { type?: string }) => {
        if (message.type === "cancel") {
          panel.dispose();
          return;
        }
        if (message.type === "diff") {
          await vscode.commands.executeCommand(
            "vscode.diff",
            originalUri,
            fixedUri,
            `AgentX Fix Diff (${result.language})`
          );
          return;
        }
        if (message.type === "apply") {
          const confirmed = await vscode.window.showWarningMessage(
            "Apply the suggested AgentX fix to your selected code?",
            { modal: true },
            "Apply Fix"
          );
          if (confirmed !== "Apply Fix") {
            return;
          }

          const doc = await vscode.workspace.openTextDocument(targetUri);
          const currentText = doc.getText(targetSelection);
          if (currentText !== originalSnapshot) {
            vscode.window.showErrorMessage(
              "AgentX: The selected code changed since analysis ran. Fix was NOT applied."
            );
            return;
          }

          const edit = new vscode.WorkspaceEdit();
          edit.replace(targetUri, targetSelection, result.fixed_code);
          const applied = await vscode.workspace.applyEdit(edit);
          if (applied) {
            vscode.window.showInformationMessage("AgentX: Suggested fix applied.");
            panel.dispose();
          } else {
            vscode.window.showErrorMessage("AgentX: Failed to apply the edit.");
          }
        }
      });
    } catch (error) {
      handleCommandError("Fix Selected Code", error);
    }
  });

  context.subscriptions.push(explainCmd, generateCmd, fixCmd);
}

export function deactivate(): void {
  // No persistent background resources to clean up.
}
