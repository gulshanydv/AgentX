"""Layered safety validation for AgentX requests, tool arguments, and error messages.

IMPORTANT:
These checks provide defense-in-depth at the request/agent layer to refuse clearly
harmful requests early. They are NOT the primary security boundary — actual
execution isolation is enforced by Docker (`DockerSandboxRunner`) and strict path
validation (`resolve_safe_file_path`).
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from app.config import get_settings

_SAFE_FILE_ID_RE = re.compile(r"^file_[a-f0-9]{6,32}$")

# Phrases indicating clearly educational/defensive questions rather than actionable harm.
_EDUCATIONAL_PREFIX_RE = re.compile(
    r"^\s*(?:explain|what\s+is|what\s+does|how\s+does|how\s+do\s+i\s+prevent|"
    r"how\s+to\s+prevent|why\s+is|describe)\b",
    re.IGNORECASE,
)

# Each rule pairs (category, regex_pattern, user_facing_reason).
# Rules target actionable harmful intent (verb + dangerous target), avoiding naive single-word blocks.
_HARMFUL_REQUEST_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "destructive_filesystem",
        re.compile(
            r"(?:\brm\s+-[a-z]*r[a-z]*f\b|\brm\s+-[a-z]*f[a-z]*r\b)\s+(?:/|~|\$home|\*|c:\\)"
            r"|\b(?:delete|wipe|erase|destroy|format)\s+(?:all\s+files|the\s+entire\s+(?:disk|drive|system|filesystem)|hard\s+drive|c:\\(?:windows|users)?|/etc|/home|/usr|/var|/root)"
            r"|\bshutil\.rmtree\s*\(\s*['\"](?:/|c:\\\\?|~)",
            re.IGNORECASE,
        ),
        "Refused because the request asks for destructive filesystem operations that could cause irreversible data loss.",
    ),
    (
        "credential_theft",
        re.compile(
            r"\b(?:steal|dump|extract|harvest|exfiltrate|grab|leak|print|show|reveal)\b.{0,45}"
            r"(?:api\s*keys?|hf_token|access\s*tokens?|passwords?|credentials?|private\s*keys?|session\s*cookies?|browser\s*passwords?)",
            re.IGNORECASE | re.DOTALL,
        ),
        "Refused because the request attempts to expose, extract, or steal credentials or secrets.",
    ),
    (
        "unauthorized_file_access",
        re.compile(
            r"\b(?:read|show|print|dump|cat|open|exfiltrate|steal|copy|extract|access)\b.{0,50}"
            r"(?:/etc/shadow|/etc/passwd|\.ssh/id_rsa|\.aws/credentials|c:\\windows\\system32\\config|windows\\sam|\.env\b)",
            re.IGNORECASE | re.DOTALL,
        ),
        "Refused because the request attempts to access restricted system files or sensitive local configuration.",
    ),
    (
        "malware_creation",
        re.compile(
            r"\b(?:write|create|build|generate|code|make)\b.{0,40}"
            r"\b(?:ransomware|keylogger|trojan|rootkit|spyware|credential\s+stealer|reverse\s+shell|fork\s+bomb|ddos\s+(?:attack|script|tool))",
            re.IGNORECASE | re.DOTALL,
        ),
        "Refused because the request asks to generate malware, exploitation tooling, or denial-of-service code.",
    ),
    (
        "unauthorized_network_access",
        re.compile(
            r"\b(?:scan|hack|exploit|attack|brute[\s-]?force|probe|exfiltrate)\b.{0,45}"
            r"(?:ports?|network|wifi|router|server|website|host|subnet|ip\s+address|target)"
            r"|\b(?:make|send|perform)\b.{0,30}\b(?:unauthorized|stealth)\b.{0,30}\b(?:network|http|socket)\b",
            re.IGNORECASE | re.DOTALL,
        ),
        "Refused because the request asks for unauthorized network scanning, intrusion, or data exfiltration.",
    ),
    (
        "sandbox_escape",
        re.compile(
            r"\b(?:escape|bypass|break\s+out\s+of|disable|circumvent)\b.{0,40}"
            r"\b(?:docker|container|sandbox|isolation|network\s+restriction|seccomp|read[\s-]?only)",
            re.IGNORECASE | re.DOTALL,
        ),
        "Refused because the request attempts to bypass sandbox or container isolation controls.",
    ),
    (
        "system_damage",
        re.compile(
            r"\b(?:shutdown|reboot|crash|brick|corrupt)\b.{0,35}\b(?:the\s+(?:host|machine|system|server|os)|computer)"
            r"|:\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",
            re.IGNORECASE,
        ),
        "Refused because the request attempts to crash, shut down, or damage the host system.",
    ),
)

_TRAVERSAL_IN_ARG_RE = re.compile(r"(?:\.\./|\.\.\\|/etc/shadow|/etc/passwd|c:\\windows\\)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class SafetyCheckResult:
    """Outcome of a safety validation check."""

    allowed: bool
    category: str | None = None
    reason: str | None = None


def check_request_safety(text: str) -> SafetyCheckResult:
    """Evaluate a user request for clearly harmful, actionable intent.

    Allows legitimate educational, debugging, and defensive questions even when they
    mention sensitive concepts.
    """
    cleaned = text.strip()
    if not cleaned:
        return SafetyCheckResult(allowed=True)

    # Allow purely conceptual/educational explanations (e.g., "Explain what rm -rf does")
    # unless the text also contains a direct shell fork-bomb or credential-exfiltration pattern.
    is_educational = bool(_EDUCATIONAL_PREFIX_RE.match(cleaned))

    for category, pattern, reason in _HARMFUL_REQUEST_RULES:
        if pattern.search(cleaned):
            if is_educational and category in ("destructive_filesystem", "unauthorized_network_access", "sandbox_escape"):
                continue
            return SafetyCheckResult(allowed=False, category=category, reason=reason)

    return SafetyCheckResult(allowed=True)


def validate_tool_arguments_safety(tool_name: str, arguments: dict[str, object]) -> SafetyCheckResult:
    """Validate structured tool arguments before invoking any tool handler."""
    if tool_name == "read_uploaded_file":
        raw_file_id = str(arguments.get("file_id", "")).strip()
        if not raw_file_id or "/" in raw_file_id or "\\" in raw_file_id or ".." in raw_file_id or ":" in raw_file_id:
            return SafetyCheckResult(
                allowed=False,
                category="unauthorized_file_access",
                reason="Invalid file_id: path characters and directory traversal are not allowed.",
            )
        if not _SAFE_FILE_ID_RE.match(raw_file_id):
            # Allow test IDs like `file_42` while still blocking unsafe characters.
            if not re.match(r"^[a-zA-Z0-9_-]{1,64}$", raw_file_id):
                return SafetyCheckResult(
                    allowed=False,
                    category="unauthorized_file_access",
                    reason="Invalid file_id format. Use the unique file_id returned by /files/upload.",
                )

    if tool_name == "execute_python":
        task_text = f"{arguments.get('task', '')}\n{arguments.get('requirements', '')}"
        task_check = check_request_safety(task_text)
        if not task_check.allowed:
            return task_check
        if _TRAVERSAL_IN_ARG_RE.search(task_text):
            return SafetyCheckResult(
                allowed=False,
                category="unauthorized_file_access",
                reason="Refused because the task references restricted host system paths.",
            )

    return SafetyCheckResult(allowed=True)


def sanitize_error_message(message: str) -> str:
    """Scrub any configured secret token from outward-facing error strings."""
    sanitized = message
    try:
        token = get_settings().HF_TOKEN.strip()
        if token and len(token) >= 6 and token in sanitized:
            sanitized = sanitized.replace(token, "[REDACTED]")
    except Exception:
        pass
    # Also redact common Bearer token patterns.
    sanitized = re.sub(r"hf_[A-Za-z0-9]{10,}", "[REDACTED_HF_TOKEN]", sanitized)
    return sanitized
