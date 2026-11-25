"""Parsers for Claude Code (`claude -p`), Codex (`app-server` JSON-RPC), and Antigravity (`agy -p`)."""

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from collector.sanitizer import sanitize_snippet, sanitize_text, strip_ansi
from collector.time_utils import normalize_reset_at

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
_INLINE_RESETS_RE = re.compile(r"(?:·|\|)?\s*resets?\s+(.+?)\s*$", re.IGNORECASE)
_CLAUDE_RESETS_LINE_RE = re.compile(r"^\s*Resets?\s+(.+?)\s*$", re.IGNORECASE)
_AGY_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")

_CODEX_PLAN_MAP = {
    "plus": "Plus",
    "pro": "Pro",
    "team": "Team",
    "enterprise": "Enterprise",
    "free": "Free",
}

_CLAUDE_CUTOFF_MARKERS = (
    "what's contributing to your usage",
    "last 24h",
    "last 7d",
    "top mcp servers",
)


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


def _format_codex_window_label(window_mins: Any, fallback: str) -> str:
    if isinstance(window_mins, bool) or not isinstance(window_mins, (int, float)):
        return fallback
    mins = int(window_mins)
    if mins == 300:
        return "5h limit"
    if mins == 10080:
        return "Weekly limit"
    if mins >= 1440 and mins % 1440 == 0:
        return f"{mins // 1440}d limit"
    if mins >= 60 and mins % 60 == 0:
        return f"{mins // 60}h limit"
    if mins > 0:
        return f"{mins}m limit"
    return fallback


def _epoch_to_iso(resets_at: Any, reference_dt: Optional[datetime]) -> Optional[str]:
    if isinstance(resets_at, bool) or not isinstance(resets_at, (int, float)):
        return None
    if resets_at <= 0:
        return None
    target_tz = (
        reference_dt.tzinfo
        if (reference_dt is not None and reference_dt.tzinfo is not None)
        else datetime.now().astimezone().tzinfo
    )
    return datetime.fromtimestamp(float(resets_at), tz=timezone.utc).astimezone(target_tz).isoformat(timespec="seconds")


def _make_codex_bucket(
    window: Any,
    fallback_label: str,
    reference_dt: Optional[datetime],
) -> Optional[Dict[str, Any]]:
    if not isinstance(window, dict):
        return None
    used_raw = window.get("usedPercent")
    if isinstance(used_raw, bool) or not isinstance(used_raw, (int, float)):
        return None
    label = _format_codex_window_label(window.get("windowDurationMins"), fallback_label)
    iso_reset = _epoch_to_iso(window.get("resetsAt"), reference_dt)
    return _make_bucket(
        label,
        float(used_raw),
        is_remaining=False,
        reset_at=iso_reset,
        reference_dt=reference_dt,
    )


def _summarize_codex_window(window: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(window, dict):
        return None
    return {
        "usedPercent": window.get("usedPercent"),
        "windowDurationMins": window.get("windowDurationMins"),
        "resetsAt": window.get("resetsAt"),
    }


def _normalize_codex_plan(plan_type: Any) -> Optional[str]:
    if not isinstance(plan_type, str) or not plan_type.strip():
        return None
    raw = plan_type.strip()
    return _CODEX_PLAN_MAP.get(raw.lower(), raw)


def parse_codex_rate_limits(
    rpc_response: Optional[Dict[str, Any]],
    raw_fallback: str = "",
    reference_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Parse Codex `app-server` `account/rateLimits/read` JSON-RPC response."""
    fallback_clean = strip_ansi(raw_fallback or "")
    fallback_lower = fallback_clean.lower()

    if not isinstance(rpc_response, dict):
        if any(
            marker in fallback_lower
            for marker in (
                "not logged in",
                "login required",
                "codex login",
                "unauthorized",
                "unauthenticated",
                "sign in with chatgpt",
            )
        ):
            return _error_record(
                "codex",
                "AUTH_REQUIRED",
                "Codex CLI にログインしていません。ターミナルで codex login を実行してください。",
                fallback_clean,
            )
        return _error_record(
            "codex",
            "PARSE_ERROR",
            "Codex app-server から有効な応答を取得できませんでした。Raw Log を確認してください。",
            fallback_clean or "Empty JSON-RPC response",
        )

    rpc_error = rpc_response.get("error")
    if rpc_error is not None:
        if isinstance(rpc_error, dict):
            err_code = rpc_error.get("code")
            err_msg = str(rpc_error.get("message") or "")
        else:
            err_code = None
            err_msg = str(rpc_error)
        err_summary = sanitize_text(f"JSON-RPC error ({err_code}): {err_msg}" if err_code is not None else err_msg, max_len=240)
        err_lower = err_msg.lower()
        if any(tok in err_lower for tok in ("auth", "login", "unauthorized", "unauthenticated", "sign in")):
            return _error_record(
                "codex",
                "AUTH_REQUIRED",
                "Codex CLI にログインしていません。ターミナルで codex login を実行してください。",
                err_summary,
            )
        return _error_record(
            "codex",
            "EXECUTION_ERROR",
            "Codex app-server の取得中にエラーが発生しました。Raw Log を確認してください。",
            err_summary,
        )

    result = rpc_response.get("result")
    if not isinstance(result, dict):
        return _error_record(
            "codex",
            "PARSE_ERROR",
            "Codex app-server の応答構造を解析できませんでした。Raw Log を確認してください。",
            fallback_clean or "Missing JSON-RPC result object",
        )

    rate_limits = result.get("rateLimits")
    by_limit_id = result.get("rateLimitsByLimitId")
    if not isinstance(rate_limits, dict) and isinstance(by_limit_id, dict):
        for candidate in by_limit_id.values():
            if isinstance(candidate, dict):
                rate_limits = candidate
                break

    if not isinstance(rate_limits, dict):
        return _error_record(
            "codex",
            "RATE_LIMIT_UNAVAILABLE",
            "Codex app-server からレート制限情報が返されませんでした。",
            json.dumps({"keys": sorted(str(k) for k in result.keys())}, ensure_ascii=False),
        )

    plan = _normalize_codex_plan(rate_limits.get("planType"))
    session_usage = _make_codex_bucket(rate_limits.get("primary"), "5h limit", reference_dt)
    weekly_usage = _make_codex_bucket(rate_limits.get("secondary"), "Weekly limit", reference_dt)

    primary_limit_id = rate_limits.get("limitId")
    extra_quotas: List[Dict[str, Any]] = []
    if isinstance(by_limit_id, dict):
        for lid, entry in by_limit_id.items():
            if lid == primary_limit_id or not isinstance(entry, dict):
                continue
            group_name = str(entry.get("limitName") or lid)
            for key, fallback_lbl in (("primary", "5h limit"), ("secondary", "Weekly limit")):
                b = _make_codex_bucket(entry.get(key), fallback_lbl, reference_dt)
                if b is not None:
                    b["group"] = sanitize_text(group_name, max_len=120)
                    extra_quotas.append(b)

    if session_usage is None and weekly_usage is None and not extra_quotas:
        return _error_record(
            "codex",
            "RATE_LIMIT_UNAVAILABLE",
            "Codex app-server のレート制限枠が空でした。",
            json.dumps({"limitId": primary_limit_id, "planType": rate_limits.get("planType")}, ensure_ascii=False),
            plan=plan,
        )

    credits = rate_limits.get("credits")
    credits_summary = (
        {
            "hasCredits": credits.get("hasCredits"),
            "unlimited": credits.get("unlimited"),
            "balance": credits.get("balance"),
        }
        if isinstance(credits, dict)
        else None
    )
    snippet_obj = {
        "limitId": primary_limit_id,
        "planType": rate_limits.get("planType"),
        "primary": _summarize_codex_window(rate_limits.get("primary")),
        "secondary": _summarize_codex_window(rate_limits.get("secondary")),
        "credits": credits_summary,
    }
    raw_summary = json.dumps(snippet_obj, ensure_ascii=False, indent=2)

    record = _base_record("codex", "ok", raw_summary, plan=plan)
    record["sessionUsage"] = session_usage
    record["weeklyUsage"] = weekly_usage
    record["extraQuotas"] = extra_quotas
    primary_bucket = (
        session_usage
        if (session_usage and (session_usage.get("resetAt") or session_usage.get("resetAtRaw")))
        else weekly_usage
    )
    record["resetAt"] = primary_bucket.get("resetAt") if primary_bucket else None
    record["resetAtRaw"] = primary_bucket.get("resetAtRaw") if primary_bucket else None
    return sanitize_record(record)


def _is_epoch_zero_reset(raw_reset: Optional[str], reference_dt: Optional[datetime]) -> bool:
    if not raw_reset:
        return False
    normalized = normalize_reset_at(raw_reset, reference_dt=reference_dt)
    if not normalized:
        return False
    try:
        return datetime.fromisoformat(normalized).timestamp() <= 0
    except ValueError:
        return False


def parse_agy_usage(raw_text: str, reference_dt: Optional[datetime] = None) -> Dict[str, Any]:
    """Parse non-PTY `agy -p \"/usage\"` TSV or table output."""
    text = strip_ansi(raw_text or "")
    lower = text.lower()
    lines = [line.rstrip() for line in text.splitlines()]

    parsed_buckets: List[Dict[str, Any]] = []

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.lower() == "quota:":
            continue

        if "\t" in stripped:
            cols = [c.strip() for c in stripped.split("\t") if c.strip()]
        else:
            cols = [c.strip() for c in re.split(r"\s{2,}", stripped) if c.strip()]

        if len(cols) < 3:
            continue

        group = cols[0]
        label = cols[1]
        pct_match = _AGY_PERCENT_RE.search(cols[2])
        if not pct_match:
            continue
        pct = float(pct_match.group(1))
        reset_raw: Optional[str] = cols[3].strip() if len(cols) >= 4 else None
        if reset_raw and _is_epoch_zero_reset(reset_raw, reference_dt):
            reset_raw = "Quota available"

        is_remaining = "used" not in label.lower()
        bucket = _make_bucket(
            label,
            pct,
            is_remaining=is_remaining,
            reset_at=reset_raw,
            reference_dt=reference_dt,
        )
        bucket["group"] = group.upper()
        parsed_buckets.append(bucket)

    if not parsed_buckets:
        if any(
            marker in lower
            for marker in (
                "currently not signed in",
                "not signed in",
                "opening authentication page",
                "sign in",
                "login required",
                "not authenticated",
            )
        ):
            return _error_record(
                "gemini",
                "AUTH_REQUIRED",
                "Antigravity CLI (agy) にサインインしていません。ターミナルで agy を起動してサインインしてください。",
                text,
            )
        return _error_record(
            "gemini",
            "PARSE_ERROR",
            "agy -p /usage の出力からクォータ情報を解析できませんでした。Raw Log を確認してください。",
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
            "agy -p /usage の GEMINI MODELS 枠を解析できませんでした。他モデル枠のみの出力だったため Raw Log を確認してください。",
            text,
        )

    record = _base_record("gemini", "ok", text, plan="Antigravity")
    record["sessionUsage"] = session_usage
    record["weeklyUsage"] = weekly_usage
    record["extraQuotas"] = extra_quotas
    primary = (
        session_usage
        if (session_usage and (session_usage.get("resetAt") or session_usage.get("resetAtRaw")))
        else weekly_usage
    )
    record["resetAt"] = primary.get("resetAt") if primary else None
    record["resetAtRaw"] = primary.get("resetAtRaw") if primary else None
    return sanitize_record(record)


def _normalize_claude_plan(auth_status: Optional[Dict[str, Any]]) -> Optional[str]:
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
    return None


def _is_claude_heading(line_str: str) -> bool:
    s_low = line_str.strip().lower()
    heading_keywords = (
        "current session",
        "current week",
        "session limit",
        "weekly limit",
        "extra usage",
        "opus",
        "sonnet",
    )
    return any(kw in s_low for kw in heading_keywords) and not s_low.startswith("total ")


def parse_claude_usage(
    raw_text: str,
    auth_status: Optional[Dict[str, Any]] = None,
    reference_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Parse `claude -p \"/usage\" --output-format json` or plain text output."""
    plan = _normalize_claude_plan(auth_status)
    raw_stripped = (raw_text or "").strip()

    body_text = raw_text or ""
    if raw_stripped.startswith("{"):
        try:
            envelope = json.loads(raw_stripped)
        except json.JSONDecodeError:
            envelope = None
        if isinstance(envelope, dict) and any(k in envelope for k in ("result", "is_error", "type")):
            result_val = envelope.get("result")
            body_text = result_val if isinstance(result_val, str) else ""
            if envelope.get("is_error") is True:
                err_clean = strip_ansi(body_text or raw_stripped)
                err_low = err_clean.lower()
                if (
                    (auth_status and auth_status.get("loggedIn") is False)
                    or "not logged in" in err_low
                    or "claude auth login" in err_low
                    or "login" in err_low
                    or "auth" in err_low
                ):
                    return _error_record(
                        "claude",
                        "AUTH_REQUIRED",
                        "Claude Code CLI が未ログイン（またはセッション切れ）です。ターミナルで claude auth login を実行するか Web Usage ページで確認してください。",
                        err_clean,
                        plan=plan,
                    )
                return _error_record(
                    "claude",
                    "EXECUTION_ERROR",
                    "Claude Code CLI がエラーを返しました。Raw Log を確認してください。",
                    err_clean,
                    plan=plan,
                )

    text = strip_ansi(body_text)
    raw_lines = [line.rstrip() for line in text.splitlines()]

    # Cut off diagnostics ("What's contributing to your usage?", MCP server breakdown, etc.)
    kept_lines: List[str] = []
    for line in raw_lines:
        low_line = line.strip().lower()
        if any(low_line.startswith(marker) for marker in _CLAUDE_CUTOFF_MARKERS):
            break
        kept_lines.append(line)

    snippet_text = "\n".join(kept_lines).strip()
    lower = snippet_text.lower()
    buckets: List[Dict[str, Any]] = []

    i = 0
    while i < len(kept_lines):
        stripped = kept_lines[i].strip()
        if not stripped:
            i += 1
            continue

        # 1. Single-line format: "Current session: 14% used · resets Nov 25 at 10:50pm (Asia/Tokyo)"
        if ":" in stripped:
            head_part, tail_part = stripped.split(":", 1)
            if _is_claude_heading(head_part):
                pm = _PCT_LEFT_USED_RE.search(tail_part)
                if pm and pm.group(2):
                    pct = float(pm.group(1))
                    is_remaining = pm.group(2).lower() in ("left", "remaining")
                    rm = _INLINE_RESETS_RE.search(tail_part[pm.end() :])
                    reset_at = rm.group(1).strip() if rm else None
                    buckets.append(
                        _make_bucket(
                            head_part.strip(),
                            pct,
                            is_remaining=is_remaining,
                            reset_at=reset_at,
                            reference_dt=reference_dt,
                        )
                    )
                    i += 1
                    continue

        # 2. Multi-line format fallback
        if _is_claude_heading(stripped):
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
            while j < min(len(kept_lines), i + 4):
                sub = kept_lines[j].strip()
                if _is_claude_heading(sub):
                    break
                if pct is None:
                    pm = _PCT_LEFT_USED_RE.search(sub)
                    if pm and (pm.group(2) or "█" in sub or "░" in sub or "[" in sub):
                        pct = float(pm.group(1))
                        is_remaining = (pm.group(2) or "used").lower() in ("left", "remaining")
                        j += 1
                        continue
                rm = _CLAUDE_RESETS_LINE_RE.match(sub)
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

        record = _base_record("claude", "ok", snippet_text, plan=plan)
        record["sessionUsage"] = session_usage
        record["weeklyUsage"] = weekly_usage
        record["extraQuotas"] = extra_quotas
        primary = (
            session_usage
            if (session_usage and (session_usage.get("resetAt") or session_usage.get("resetAtRaw")))
            else weekly_usage
        )
        record["resetAt"] = primary.get("resetAt") if primary else None
        record["resetAtRaw"] = primary.get("resetAtRaw") if primary else None
        return sanitize_record(record)

    if (
        (auth_status and auth_status.get("loggedIn") is False)
        or "total cost:" in lower
        or "auth token: none" in lower
        or re.search(r"auth token:\s*none", lower)
        or "not logged in" in lower
        or "claude auth login" in lower
        or "please run /login" in lower
    ):
        return _error_record(
            "claude",
            "AUTH_REQUIRED",
            "Claude Code CLI が未ログイン（またはセッション切れ）です。ターミナルで claude auth login を実行するか Web Usage ページで確認してください。",
            snippet_text,
            plan=plan,
        )

    return _error_record(
        "claude",
        "PARSE_ERROR",
        "Claude Code -p /usage の出力を解析できませんでした。Raw Log を確認してください。",
        snippet_text,
        plan=plan,
    )
