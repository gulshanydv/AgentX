/**
 * Lightweight HTTP client for the AgentX FastAPI backend.
 * Uses Node's built-in fetch + AbortController and validates every response shape.
 */

export interface ExplainResponse {
  success: true;
  language: string;
  explanation: string;
  model: string;
}

export interface GenerateResponse {
  success: true;
  language: string;
  code: string;
  model: string;
}

export interface FixResponse {
  success: true;
  language: string;
  original_code: string;
  fixed_code: string;
  explanation: string;
  model: string;
}

export class AgentXApiError extends Error {
  constructor(
    message: string,
    public readonly statusCode?: number,
    public readonly errorCode?: string
  ) {
    super(message);
    this.name = "AgentXApiError";
  }
}

function normalizeBaseUrl(rawUrl: string): string {
  const trimmed = rawUrl.trim().replace(/\/+$/, "");
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new AgentXApiError(
      `Invalid AgentX backend URL '${rawUrl}'. Expected http:// or https:// URL.`
    );
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new AgentXApiError(
      `Unsupported backend URL protocol '${parsed.protocol}'. Use http:// or https://.`
    );
  }
  return trimmed;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function assertNonEmptyString(
  obj: Record<string, unknown>,
  key: string,
  endpoint: string
): string {
  const value = obj[key];
  if (typeof value !== "string" || value.trim().length === 0) {
    throw new AgentXApiError(
      `Invalid response from ${endpoint}: missing or empty '${key}' field.`
    );
  }
  return value;
}

export class AgentXApiClient {
  private readonly baseUrl: string;
  private readonly timeoutMs: number;

  constructor(baseUrl: string, timeoutMs: number) {
    this.baseUrl = normalizeBaseUrl(baseUrl);
    this.timeoutMs = Math.max(1000, Math.min(timeoutMs, 300000));
  }

  private async postJson(
    endpoint: string,
    payload: Record<string, unknown>
  ): Promise<Record<string, unknown>> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);

    let response: Response;
    try {
      response = await fetch(`${this.baseUrl}${endpoint}`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body: JSON.stringify(payload),
        signal: controller.signal,
      });
    } catch (error) {
      if (error instanceof Error && error.name === "AbortError") {
        throw new AgentXApiError(
          `Request to AgentX backend timed out after ${Math.round(this.timeoutMs / 1000)}s.`
        );
      }
      const detail = error instanceof Error ? error.message : String(error);
      throw new AgentXApiError(
        `Cannot connect to AgentX backend at ${this.baseUrl}. Ensure FastAPI is running. (${detail})`
      );
    } finally {
      clearTimeout(timer);
    }

    let parsed: unknown;
    try {
      parsed = await response.json();
    } catch {
      throw new AgentXApiError(
        `AgentX backend returned invalid JSON from ${endpoint} (HTTP ${response.status}).`,
        response.status
      );
    }

    if (!isRecord(parsed)) {
      throw new AgentXApiError(
        `AgentX backend returned an unexpected non-object payload from ${endpoint}.`,
        response.status
      );
    }

    if (!response.ok || parsed.success !== true) {
      const errorCode =
        typeof parsed.error === "string" ? parsed.error : "backend_error";
      const detail =
        typeof parsed.detail === "string"
          ? parsed.detail
          : `Request to ${endpoint} failed with HTTP ${response.status}.`;
      throw new AgentXApiError(detail, response.status, errorCode);
    }

    return parsed;
  }

  async explainCode(
    code: string,
    language: string,
    context?: string
  ): Promise<ExplainResponse> {
    const data = await this.postJson("/vscode/explain", {
      code,
      language,
      context: context?.trim() || undefined,
    });
    return {
      success: true,
      language: assertNonEmptyString(data, "language", "/vscode/explain"),
      explanation: assertNonEmptyString(data, "explanation", "/vscode/explain"),
      model: assertNonEmptyString(data, "model", "/vscode/explain"),
    };
  }

  async generateCode(
    prompt: string,
    language: string,
    context?: string
  ): Promise<GenerateResponse> {
    const data = await this.postJson("/vscode/generate", {
      prompt,
      language,
      context: context?.trim() || undefined,
    });
    return {
      success: true,
      language: assertNonEmptyString(data, "language", "/vscode/generate"),
      code: assertNonEmptyString(data, "code", "/vscode/generate"),
      model: assertNonEmptyString(data, "model", "/vscode/generate"),
    };
  }

  async fixCode(
    code: string,
    language: string,
    errorDetails?: string
  ): Promise<FixResponse> {
    const data = await this.postJson("/vscode/fix", {
      code,
      language,
      error_details: errorDetails?.trim() || undefined,
    });
    return {
      success: true,
      language: assertNonEmptyString(data, "language", "/vscode/fix"),
      original_code: assertNonEmptyString(data, "original_code", "/vscode/fix"),
      fixed_code: assertNonEmptyString(data, "fixed_code", "/vscode/fix"),
      explanation: assertNonEmptyString(data, "explanation", "/vscode/fix"),
      model: assertNonEmptyString(data, "model", "/vscode/fix"),
    };
  }
}
