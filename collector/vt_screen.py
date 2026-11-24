"""Lightweight VT100 screen emulator and secret/PII sanitizer."""

import re
from typing import List


_CSI_RE = re.compile(r"\x1b\[([0-9;?]*)(?:([ -/]*))([@-~])")
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_DCS_APC_PM_RE = re.compile(r"\x1b[PX^_][^\x1b]*(?:\x1b\\|\x07)")
_CHARSET_RE = re.compile(r"\x1b[()*+][A-Za-z0-9]")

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


def render_vt_screen(raw: str, rows: int = 60, cols: int = 120) -> str:
    """Render ANSI/VT100 terminal output onto a virtual character grid."""
    if not raw:
        return ""

    grid: List[List[str]] = [[" "] * cols for _ in range(rows)]
    r = 0
    c = 0
    i = 0
    n = len(raw)

    while i < n:
        ch = raw[i]
        if ch == "\x1b":
            if i + 1 < n and raw[i + 1] == "[":
                m = _CSI_RE.match(raw, i)
                if m:
                    params = m.group(1)
                    cmd = m.group(3)
                    nums = [int(x) for x in re.findall(r"\d+", params)] if params else []

                    if cmd in ("H", "f"):
                        row_num = nums[0] if len(nums) >= 1 else 1
                        col_num = nums[1] if len(nums) >= 2 else 1
                        r = max(0, min(rows - 1, row_num - 1))
                        c = max(0, min(cols - 1, col_num - 1))
                    elif cmd == "A":
                        r = max(0, r - (nums[0] if nums else 1))
                    elif cmd == "B":
                        r = min(rows - 1, r + (nums[0] if nums else 1))
                    elif cmd == "C":
                        c = min(cols - 1, c + (nums[0] if nums else 1))
                    elif cmd == "D":
                        c = max(0, c - (nums[0] if nums else 1))
                    elif cmd == "E":
                        r = min(rows - 1, r + (nums[0] if nums else 1))
                        c = 0
                    elif cmd == "F":
                        r = max(0, r - (nums[0] if nums else 1))
                        c = 0
                    elif cmd == "G":
                        c = max(0, min(cols - 1, (nums[0] - 1) if nums else 0))
                    elif cmd == "d":
                        r = max(0, min(rows - 1, (nums[0] - 1) if nums else 0))
                    elif cmd == "J":
                        mode = nums[0] if nums else 0
                        if mode in (2, 3):
                            grid = [[" "] * cols for _ in range(rows)]
                        elif mode == 0:
                            for cc in range(c, cols):
                                grid[r][cc] = " "
                            for rr in range(r + 1, rows):
                                grid[rr] = [" "] * cols
                        elif mode == 1:
                            for rr in range(0, r):
                                grid[rr] = [" "] * cols
                            for cc in range(0, min(cols, c + 1)):
                                grid[r][cc] = " "
                    elif cmd == "K":
                        mode = nums[0] if nums else 0
                        if mode == 0:
                            for cc in range(c, cols):
                                grid[r][cc] = " "
                        elif mode == 1:
                            for cc in range(0, min(cols, c + 1)):
                                grid[r][cc] = " "
                        elif mode == 2:
                            grid[r] = [" "] * cols
                    i = m.end()
                    continue

            if i + 1 < n and raw[i + 1] == "]":
                m = _OSC_RE.match(raw, i)
                if m:
                    i = m.end()
                    continue

            if i + 1 < n and raw[i + 1] in "PX^_":
                m = _DCS_APC_PM_RE.match(raw, i)
                if m:
                    i = m.end()
                    continue

            if i + 1 < n and raw[i + 1] in "()*+":
                m = _CHARSET_RE.match(raw, i)
                if m:
                    i = m.end()
                    continue

            i += 2
            continue

        if ch == "\r":
            c = 0
        elif ch == "\n":
            if r < rows - 1:
                r += 1
            else:
                grid.pop(0)
                grid.append([" "] * cols)
        elif ch == "\b":
            c = max(0, c - 1)
        elif ch == "\t":
            c = min(cols - 1, ((c // 8) + 1) * 8)
        elif ord(ch) >= 32 and ch != "\x7f":
            if 0 <= r < rows and 0 <= c < cols:
                grid[r][c] = ch
                c += 1
        i += 1

    lines = ["".join(row).rstrip() for row in grid]
    return "\n".join(line for line in lines if line.strip())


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
    """Redact emails, tokens (including wrapped), and IDs from short strings."""
    if not text:
        return ""
    cleaned = _redact_secret_blocks(text)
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
    """Redact emails, tokens, and session/workspace IDs and trim length."""
    if not text:
        return ""

    cleaned = _redact_secret_blocks(text)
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
