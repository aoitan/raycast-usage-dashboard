"""ANSI stripping and secret/PII sanitizer for CLI outputs."""

import re
from typing import List

_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_DCS_APC_PM_RE = re.compile(r"\x1b[PX^_][^\x1b]*(?:\x1b\\|\x07)")
_CHARSET_RE = re.compile(r"\x1b[()*+][A-Za-z0-9]")
_OTHER_ESC_RE = re.compile(r"\x1b.")

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_BEARER_MULTILINE_RE = re.compile(
    r"(?i)(Bearer\s+)([A-Za-z0-9._~+/=-]{6,}(?:\r?\n[ \t]*[A-Za-z0-9._~+/=-]{4,})*)"
)
_KNOWN_TOKEN_MULTILINE_RE = re.compile(
    r"\b(?:"
    r"sk-ant-[A-Za-z0-9._~+/=-]{4,}"
    r"|sk-proj-[A-Za-z0-9._~+/=-]{4,}"
    r"|sk-[A-Za-z0-9._~+/=-]{16,}"
    r"|AIza[0-9A-Za-z_-]{16,}"
    r"|gh[pousr]_[0-9A-Za-z]{16,}"
    r"|ya29\.[0-9A-Za-z._-]{12,}"
    r"|xox[baprs]-[0-9A-Za-z-]{10,}"
    r"|AKIA[0-9A-Z]{12,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}"
    r")(?:\r?\n[ \t]*[A-Za-z0-9._~+/=-]{4,})*"
)
_SECRET_LABEL_LINE_RE = re.compile(
    r"(?i)^(\s*(?:[-*]\s+)?(?:authorization|bearer|api[_ -]?key|access[_ -]?token|refresh[_ -]?token|"
    r"id[_ -]?token|oauth[_ -]?token|auth[_ -]?token|client[_ -]?secret|secret[_ -]?key|"
    r"private[_ -]?key|x-api-key|cookie|set-cookie|password|passphrase|credential)\s*[:=]\s*)(.+)$"
)
_BENIGN_SECRET_VALUES = {"none", "null", "false", "true", "n/a", "unset", "missing", "(none)", "[redacted-token]"}
_WRAPPED_CONT_LINE_RE = re.compile(r"^[ \t]*([A-Za-z0-9._~+/=-]{6,})[ \t]*$")
_LONG_OPAQUE_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_/:~.-])([A-Za-z0-9._~+/=-]{32,})(?![A-Za-z0-9_/:.-])")
_LABELED_ID_RE = re.compile(
    r"(?i)((?:ChatGPT\s+workspace|workspace|Session(?:\s+ID)?|Account\s*ID|Organization\s*ID|User\s*ID)\s*:\s*)"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[A-Za-z0-9_-]{16,})"
)
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)


def strip_ansi(text: str) -> str:
    """Remove ANSI/VT escape sequences and normalize line endings."""
    if not text:
        return ""
    cleaned = _OSC_RE.sub("", text)
    cleaned = _DCS_APC_PM_RE.sub("", cleaned)
    cleaned = _CSI_RE.sub("", cleaned)
    cleaned = _CHARSET_RE.sub("", cleaned)
    cleaned = _OTHER_ESC_RE.sub("", cleaned)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "")
    return cleaned


def _is_mixed_opaque_token(value: str) -> bool:
    if value.startswith(("http://", "https://", "/", "~/")):
        return False
    if set(value) <= set("-_=."):
        return False
    has_alpha = any(ch.isalpha() for ch in value)
    has_digit_or_sym = any(ch.isdigit() or ch in "_+/=-." for ch in value)
    return has_alpha and has_digit_or_sym


def _redact_secret_blocks(text: str) -> str:
    """Redact secret-bearing lines and any wrapped token continuation lines immediately following."""
    cleaned = _BEARER_MULTILINE_RE.sub(r"\1[redacted-token]", text)
    cleaned = _KNOWN_TOKEN_MULTILINE_RE.sub("[redacted-token]", cleaned)

    out_lines: List[str] = []
    in_secret_block = False

    for line in cleaned.splitlines():
        m_label = _SECRET_LABEL_LINE_RE.match(line)
        if m_label:
            prefix, val = m_label.group(1), m_label.group(2).strip()
            if val.lower() in _BENIGN_SECRET_VALUES:
                in_secret_block = False
                out_lines.append(line)
            else:
                out_lines.append(f"{prefix}[redacted-token]")
                in_secret_block = True
            continue

        if "[redacted-token]" in line and line.rstrip().endswith("[redacted-token]"):
            out_lines.append(line)
            in_secret_block = True
            continue

        if in_secret_block:
            cont = _WRAPPED_CONT_LINE_RE.match(line)
            if cont and not cont.group(1).startswith(("http", "/", "~/")):
                continue
            in_secret_block = False

        def _replace_long(match: re.Match) -> str:
            token = match.group(1)
            return "[redacted-token]" if _is_mixed_opaque_token(token) else token

        redacted_line = _LONG_OPAQUE_TOKEN_RE.sub(_replace_long, line)
        out_lines.append(redacted_line)

    return "\n".join(out_lines)


def sanitize_text(text: str, max_len: int = 500) -> str:
    """Strip ANSI escapes and redact emails, tokens (including wrapped), and IDs from short strings."""
    if not text:
        return ""
    cleaned = strip_ansi(text)
    cleaned = _redact_secret_blocks(cleaned)
    cleaned = _EMAIL_RE.sub("[redacted-email]", cleaned)
    cleaned = _LABELED_ID_RE.sub(r"\1[redacted-id]", cleaned)
    cleaned = _UUID_RE.sub("[redacted-id]", cleaned)
    cleaned = cleaned.strip()

    if len(cleaned) <= max_len:
        return cleaned
    if max_len <= 3:
        return cleaned[:max_len]
    return cleaned[: max_len - 3] + "..."


def sanitize_snippet(text: str, max_len: int = 2500) -> str:
    """Strip ANSI escapes, redact emails/tokens/IDs, and trim snippet length."""
    if not text:
        return ""

    cleaned = strip_ansi(text)
    cleaned = _redact_secret_blocks(cleaned)
    cleaned = _EMAIL_RE.sub("[redacted-email]", cleaned)
    cleaned = _LABELED_ID_RE.sub(r"\1[redacted-id]", cleaned)
    cleaned = _UUID_RE.sub("[redacted-id]", cleaned)
    cleaned = cleaned.strip()

    if len(cleaned) <= max_len:
        return cleaned

    marker = "\n...[truncated]...\n"
    if max_len <= len(marker) + 10:
        return cleaned[-max_len:]

    head_len = max(0, (max_len - len(marker)) // 3)
    tail_len = max_len - len(marker) - head_len
    return f"{cleaned[:head_len]}{marker}{cleaned[-tail_len:]}"
