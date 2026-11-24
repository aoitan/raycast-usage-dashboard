"""Parsers for Claude Code, OpenAI Codex CLI, and Antigravity CLI (agy)."""

import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from collector.time_utils import normalize_reset_at
from collector.vt_screen import sanitize_snippet, sanitize_text

SERVICE_METADATA: Dict[str, Dict[str, str]] = {
    "claude": {
        "displayName": "Claude Code",
        "sourceCli": "claude",
        "usageUrl": "https://claude.ai/settings/usage",
    },
    "codex": {
        "displayName": "ChatGPT (Codex)",
        "sourceCli": "codex",
        "usageUrl": "https://chatgpt.com/codex/settings/usage",
    },
    "gemini": {
        "displayName": "Gemini (Antigravity)",
        "sourceCli": "agy",
        "usageUrl": "https://antigravity.google",
    },
}

_PCT_LEFT_USED_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(left|used|remaining)?", re.IGNORECASE)
_CODEX_ACCOUNT_RE = re.compile(r"Account:\s+\S+\s*\(([^)]+)\)", re.IGNORECASE)
_CODEX_LIMIT_RE = re.compile(
    r"(5h\s+limit|Weekly\s+limit)\s*:\s*.*?(\d+(?:\.\d+)?)\s*%\s*(left|used)(?:.*?\(resets?\s+([^)]+)\))?",
    re.IGNORECASE,
)
_CLAUDE_RESETS_RE = re.compile(r"^\s*Resets\s+(.+?)\s*$", re.IGNORECASE)
_AGY_REFRESH_RE = re.compile(r"^\s*(Refreshes\s+in\s+.+?)\s*$", re.IGNORECASE)
_AGY_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def _clamp_round(value: float) -> float:
    return round(max(0.0, min(100.0, float(value))), 2)


def _make_bucket(
    label: str,
    percent: float,
    is_remaining: bool,
    reset_at: Optional[str] = None,
    detail: Optional[str] = None,
    reference_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    if is_remaining:
        remaining = _clamp_round(percent)
        used = _clamp_round(100.0 - remaining)
    else:
        used = _clamp_round(percent)
        remaining = _clamp_round(100.0 - used)

    raw_reset = sanitize_text(reset_at.strip(), max_len=120) if reset_at and reset_at.strip() else None
    normalized_iso = normalize_reset_at(raw_reset, reference_dt=reference_dt)

    bucket: Dict[str, Any] = {
        "label": sanitize_text(label, max_len=120),
        "usedPercent": used,
        "remainingPercent": remaining,
        "resetAt": normalized_iso,
        "resetAtRaw": raw_reset,
    }
    if detail:
        cleaned_detail = sanitize_text(detail, max_len=240)
        if cleaned_detail:
            bucket["detail"] = cleaned_detail
    return bucket


def _sanitize_bucket(bucket: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not isinstance(bucket, dict):
        return None
    sanitized = dict(bucket)
    if isinstance(sanitized.get("label"), str):
        sanitized["label"] = sanitize_text(sanitized["label"], max_len=120)
    if isinstance(sanitized.get("resetAtRaw"), str):
        sanitized["resetAtRaw"] = sanitize_text(sanitized["resetAtRaw"], max_len=120)
    if isinstance(sanitized.get("detail"), str):
        sanitized["detail"] = sanitize_text(sanitized["detail"], max_len=240)
    if isinstance(sanitized.get("group"), str):
        sanitized["group"] = sanitize_text(sanitized["group"], max_len=120)
    return sanitized


def sanitize_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Ensure all persisted text fields in a usage record are scrubbed for secrets/PII."""
    cleaned = dict(record)
    if isinstance(cleaned.get("plan"), str):
        cleaned["plan"] = sanitize_text(cleaned["plan"], max_len=80) or None
    if isinstance(cleaned.get("resetAtRaw"), str):
        cleaned["resetAtRaw"] = sanitize_text(cleaned["resetAtRaw"], max_len=120) or None
    if isinstance(cleaned.get("rawSnippet"), str):
        cleaned["rawSnippet"] = sanitize_snippet(cleaned["rawSnippet"])
    if isinstance(cleaned.get("error"), dict):
        err = dict(cleaned["error"])
        if isinstance(err.get("message"), str):
            err["message"] = sanitize_text(err["message"], max_len=300)
        cleaned["error"] = err
    if isinstance(cleaned.get("sessionUsage"), dict):
        cleaned["sessionUsage"] = _sanitize_bucket(cleaned["sessionUsage"])
    if isinstance(cleaned.get("weeklyUsage"), dict):
        cleaned["weeklyUsage"] = _sanitize_bucket(cleaned["weeklyUsage"])
    if isinstance(cleaned.get("extraQuotas"), list):
        cleaned["extraQuotas"] = [
            b for b in (_sanitize_bucket(item) for item in cleaned["extraQuotas"]) if b is not None
        ]
    return cleaned


def _base_record(
    service: str,
    status: str,
    raw_text: str,
    plan: Optional[str] = None,
    source_cli: Optional[str] = None,
) -> Dict[str, Any]:
    meta = SERVICE_METADATA[service]
    clean_plan = sanitize_text(plan, max_len=80) if plan else None
    return {
        "service": service,
        "displayName": meta["displayName"],
        "sourceCli": source_cli or meta["sourceCli"],
        "plan": clean_plan or None,
        "status": status,
        "sessionUsage": None,
        "weeklyUsage": None,
        "extraQuotas": [],
        "resetAt": None,
        "resetAtRaw": None,
        "error": None,
        "usageUrl": meta["usageUrl"],
        "rawSnippet": sanitize_snippet(raw_text),
    }


def _error_record(
    service: str,
    code: str,
    message: str,
    raw_text: str,
    plan: Optional[str] = None,
    source_cli: Optional[str] = None,
) -> Dict[str, Any]:
    record = _base_record(service, "error", raw_text, plan=plan, source_cli=source_cli)
    record["error"] = {
        "code": code,
        "message": sanitize_text(message, max_len=300),
    }
    return sanitize_record(record)


def parse_codex_status(raw_text: str, reference_dt: Optional[datetime] = None) -> Dict[str, Any]:
    """Parse OpenAI Codex `/status` TUI screen text."""
    text = raw_text or ""
    lower = text.lower()

    if "trust this folder?" in lower or "trust and continue" in lower:
        return _error_record(
            "codex",
            "TRUST_PROMPT",
            "Codex がフォルダ信頼確認プロンプトで停止しました。作業ディレクトリ（または設定の Codex Working Directory）で一度手動起動して信頼するか、信頼済みフォルダを指定してください。",
            text,
        )

    if any(
        marker in lower
        for marker in ("sign in with chatgpt", "please run codex login", "not logged in", "login required")
    ):
        return _error_record(
            "codex",
            "AUTH_REQUIRED",
            "Codex CLI にログインしていません。ターミナルで codex login を実行してください。",
            text,
        )

    plan_match = _CODEX_ACCOUNT_RE.search(text)
    plan = plan_match.group(1).strip() if plan_match else None

    session_usage: Optional[Dict[str, Any]] = None
    weekly_usage: Optional[Dict[str, Any]] = None

    for line in text.splitlines():
        m = _CODEX_LIMIT_RE.search(line)
        if not m:
            continue
        kind = m.group(1).lower()
        pct = float(m.group(2))
        is_remaining = m.group(3).lower() == "left"
        reset_at = m.group(4).strip() if m.group(4) else None
        if "5h" in kind:
            session_usage = _make_bucket(
                "5h limit", pct, is_remaining=is_remaining, reset_at=reset_at, reference_dt=reference_dt
            )
        elif "weekly" in kind:
            weekly_usage = _make_bucket(
                "Weekly limit", pct, is_remaining=is_remaining, reset_at=reset_at, reference_dt=reference_dt
            )

    if session_usage or weekly_usage:
        record = _base_record("codex", "ok", text, plan=plan)
        record["sessionUsage"] = session_usage
        record["weeklyUsage"] = weekly_usage
        primary = session_usage if (session_usage and (session_usage.get("resetAt") or session_usage.get("resetAtRaw"))) else weekly_usage
        record["resetAt"] = primary.get("resetAt") if primary else None
        record["resetAtRaw"] = primary.get("resetAtRaw") if primary else None
        return sanitize_record(record)

    if "chatgpt.com/settings/usage" in lower or "account:" in lower or "openai codex" in lower:
        return _error_record(
            "codex",
            "RATE_LIMIT_UNAVAILABLE",
            "Codex /status は開けましたがレート制限枠が未描画です。時間をおいて再試行するか Web ページを確認してください。",
            text,
            plan=plan,
        )

    return _error_record(
        "codex",
        "PARSE_ERROR",
        "Codex /status の出力形式を解析できませんでした。Raw Log を確認してください。",
        text,
        plan=plan,
    )


def _is_agy_group_header(stripped: str) -> bool:
    upper = stripped.upper()
    if upper in ("GEMINI MODELS", "CLAUDE AND GPT MODELS", "GEMINI 4 ARGON"):
        return True
    return (
        5 <= len(stripped) <= 40
        and stripped == upper
        and any(ch.isalpha() for ch in stripped)
        and not stripped.startswith(("│", "└", "↑", "─"))
        and "LIMIT" not in upper
        and "ACCOUNT" not in upper
        and "QUOTA" not in upper
        and "REFRESHES" not in upper
    )


def _is_agy_limit_heading(stripped: str) -> bool:
    lower = stripped.lower()
    if stripped.startswith(("│", "└", "↑")):
        return False
    return (
        "limit remaining" in lower
        or "weekly limit" in lower
        or "five hour limit" in lower
        or "5-hour limit" in lower
    )


def parse_agy_usage(raw_text: str, reference_dt: Optional[datetime] = None) -> Dict[str, Any]:
    """Parse Antigravity CLI (`agy`) `/usage` Models & Quota panel."""
    text = raw_text or ""
    lower = text.lower()
    lines = [line.rstrip() for line in text.splitlines()]

    has_panel = "models & quota" in lower or "limit remaining" in lower or "weekly limit" in lower
    if not has_panel and (
        "currently not signed in" in lower or "opening authentication page" in lower or "sign in" in lower
    ):
        return _error_record(
            "gemini",
            "AUTH_REQUIRED",
            "Antigravity CLI (agy) にサインインしていません。ターミナルで agy を起動してサインインしてください。",
            text,
        )

    current_group: Optional[str] = None
    group_models: Dict[str, str] = {}
    parsed_buckets: List[Dict[str, Any]] = []

    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if not stripped:
            i += 1
            continue

        if _is_agy_group_header(stripped):
            current_group = stripped.upper()
            i += 1
            continue

        if current_group and stripped.lower().startswith("models within this group:"):
            group_models[current_group] = stripped.split(":", 1)[1].strip()
            i += 1
            continue

        if current_group and _is_agy_limit_heading(stripped):
            label = stripped
            pct: Optional[float] = None
            reset_at: Optional[str] = None
            detail = group_models.get(current_group)

            j = i + 1
            while j < min(len(lines), i + 4):
                sub = lines[j].strip()
                # Stop before crossing into another heading, group, or panel footer.
                if _is_agy_group_header(sub) or _is_agy_limit_heading(sub):
                    break
                if sub.lower().startswith("models within this group:") or sub.startswith(("│", "↑/↓", "└")):
                    break

                if pct is None:
                    pm = _AGY_PERCENT_RE.search(sub)
                    if pm:
                        pct = float(pm.group(1))
                        j += 1
                        continue
                rm = _AGY_REFRESH_RE.match(sub)
                if rm:
                    reset_at = rm.group(1).strip()
                    j += 1
                    break
                if sub.lower() == "quota available":
                    reset_at = "Quota available"
                    j += 1
                    break
                j += 1

            if pct is not None:
                is_remaining = "used" not in label.lower()
                bucket = _make_bucket(
                    label,
                    pct,
                    is_remaining=is_remaining,
                    reset_at=reset_at,
                    detail=detail,
                    reference_dt=reference_dt,
                )
                bucket["group"] = current_group
                parsed_buckets.append(bucket)
            i = j
            continue

        i += 1

    if not parsed_buckets:
        return _error_record(
            "gemini",
            "PARSE_ERROR",
            "agy /usage の出力からクォータ情報を解析できませんでした。Raw Log を確認してください。",
            text,
        )

    session_usage: Optional[Dict[str, Any]] = None
    weekly_usage: Optional[Dict[str, Any]] = None
    extra_quotas: List[Dict[str, Any]] = []

    # Strictly keep primary indicators scoped to GEMINI MODELS; never promote other model groups.
    for b in parsed_buckets:
        is_gemini_group = b["group"] == "GEMINI MODELS"
        lbl = b["label"].lower()
        if is_gemini_group and ("five hour" in lbl or "5-hour" in lbl or "5h" in lbl) and session_usage is None:
            session_usage = {k: v for k, v in b.items() if k != "group"}
        elif is_gemini_group and "weekly" in lbl and weekly_usage is None:
            weekly_usage = {k: v for k, v in b.items() if k != "group"}
        else:
            extra_quotas.append(b)

    if session_usage is None and weekly_usage is None:
        return _error_record(
            "gemini",
            "PARSE_ERROR",
            "agy /usage の GEMINI MODELS 枠を解析できませんでした。他モデル枠のみの出力だったため Raw Log を確認してください。",
            text,
        )

    record = _base_record("gemini", "ok", text, plan="Antigravity")
    record["sessionUsage"] = session_usage
    record["weeklyUsage"] = weekly_usage
    record["extraQuotas"] = extra_quotas
    primary = session_usage if (session_usage and (session_usage.get("resetAt") or session_usage.get("resetAtRaw"))) else weekly_usage
    record["resetAt"] = primary.get("resetAt") if primary else None
    record["resetAtRaw"] = primary.get("resetAtRaw") if primary else None
    return sanitize_record(record)


def _normalize_claude_plan(
    auth_status: Optional[Dict[str, Any]],
    fallback_plan: Optional[str],
) -> Optional[str]:
    if auth_status and isinstance(auth_status, dict):
        sub = auth_status.get("subscriptionType") or auth_status.get("billingType")
        if isinstance(sub, str) and sub.strip():
            s = sub.strip().lower()
            mapping = {
                "pro": "Pro",
                "claude_pro": "Claude Pro",
                "max": "Max",
                "claude_max": "Claude Max",
                "team": "Team",
                "enterprise": "Enterprise",
                "apple_subscription": "Claude Pro",
            }
            return mapping.get(s, sub.strip())
    return fallback_plan


def parse_claude_usage(
    raw_text: str,
    auth_status: Optional[Dict[str, Any]] = None,
    fallback_plan: Optional[str] = None,
    reference_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Parse Claude Code `/usage` screen output."""
    text = raw_text or ""
    lower = text.lower()
    plan = _normalize_claude_plan(auth_status, fallback_plan)

    if "do you trust the files" in lower or "trust this folder" in lower:
        return _error_record(
            "claude",
            "TRUST_PROMPT",
            "Claude Code がディレクトリ信頼プロンプトで停止しました。作業ディレクトリで一度手動起動して信頼してください。",
            text,
            plan=plan,
        )

    lines = [line.rstrip() for line in text.splitlines()]
    buckets: List[Dict[str, Any]] = []

    heading_keywords = (
        "current session",
        "current week",
        "session limit",
        "weekly limit",
        "extra usage",
        "opus",
        "sonnet",
    )

    def _is_heading(line_str: str) -> bool:
        s_low = line_str.strip().lower()
        return any(kw in s_low for kw in heading_keywords) and not s_low.startswith("total ")

    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if _is_heading(stripped):
            label = stripped
            pct: Optional[float] = None
            is_remaining = False
            reset_at: Optional[str] = None

            inline_pct = _PCT_LEFT_USED_RE.search(stripped)
            if inline_pct and inline_pct.group(2):
                pct = float(inline_pct.group(1))
                is_remaining = inline_pct.group(2).lower() in ("left", "remaining")
                label = re.split(r"[\[\u2580-\u259f]|\d+(?:\.\d+)?\s*%", stripped)[0].strip() or stripped

            j = i + 1
            while j < min(len(lines), i + 4):
                sub = lines[j].strip()
                if _is_heading(sub):
                    break
                if pct is None:
                    pm = _PCT_LEFT_USED_RE.search(sub)
                    if pm and (pm.group(2) or "█" in sub or "░" in sub or "[" in sub):
                        pct = float(pm.group(1))
                        is_remaining = (pm.group(2) or "used").lower() in ("left", "remaining")
                        j += 1
                        continue
                rm = _CLAUDE_RESETS_RE.match(sub)
                if rm:
                    reset_at = rm.group(1).strip()
                    j += 1
                    break
                j += 1

            if pct is not None:
                buckets.append(
                    _make_bucket(
                        label,
                        pct,
                        is_remaining=is_remaining,
                        reset_at=reset_at,
                        reference_dt=reference_dt,
                    )
                )
            i = max(i + 1, j)
            continue

        i += 1

    if buckets:
        session_usage: Optional[Dict[str, Any]] = None
        weekly_usage: Optional[Dict[str, Any]] = None
        extra_quotas: List[Dict[str, Any]] = []

        for b in buckets:
            lbl = b["label"].lower()
            if "session" in lbl and session_usage is None:
                session_usage = b
            elif (
                "week" in lbl
                and "sonnet" not in lbl
                and "opus" not in lbl
                and "haiku" not in lbl
                and weekly_usage is None
            ):
                weekly_usage = b
            else:
                extra_item = dict(b)
                extra_item["group"] = "Claude Code"
                extra_quotas.append(extra_item)

        record = _base_record("claude", "ok", text, plan=plan)
        record["sessionUsage"] = session_usage
        record["weeklyUsage"] = weekly_usage
        record["extraQuotas"] = extra_quotas
        primary = session_usage if (session_usage and (session_usage.get("resetAt") or session_usage.get("resetAtRaw"))) else weekly_usage
        record["resetAt"] = primary.get("resetAt") if primary else None
        record["resetAtRaw"] = primary.get("resetAtRaw") if primary else None
        return sanitize_record(record)

    if (
        (auth_status and auth_status.get("loggedIn") is False)
        or "total cost:" in lower
        or "auth token:        none" in lower
        or "auth token: none" in lower
        or "not logged in" in lower
        or "claude auth login" in lower
    ):
        return _error_record(
            "claude",
            "AUTH_REQUIRED",
            "Claude Code CLI が未ログイン（またはセッション切れ）です。ターミナルで claude auth login を実行するか Web Usage ページで確認してください。",
            text,
            plan=plan,
        )

    return _error_record(
        "claude",
        "PARSE_ERROR",
        "Claude Code /usage の出力を解析できませんでした。Raw Log を確認してください。",
        text,
        plan=plan,
    )
