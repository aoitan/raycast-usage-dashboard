#!/usr/bin/env python3
"""Collect subscription usage from Claude Code, Codex CLI, and Antigravity CLI (agy)."""

import argparse
import atexit
import fcntl
import json
import math
import os
import signal
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

# Ensure `from collector.*` works whether executed directly or from assets/collector/.
_REPO_OR_ASSETS_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_OR_ASSETS_ROOT not in sys.path:
    sys.path.insert(0, _REPO_OR_ASSETS_ROOT)

from collector.parsers import (
    SERVICE_METADATA,
    _error_record,
    _make_bucket,
    parse_agy_usage,
    parse_claude_usage,
    parse_codex_status,
    sanitize_record,
)
from collector.pty_runner import (
    SHUTDOWN_EVENT,
    build_child_env,
    resolve_binary,
    run_pty_command,
    run_short_command,
    terminate_all_active_pgids,
)
from collector.vt_screen import sanitize_snippet

DEFAULT_OUTPUT_PATH = Path.home() / ".cache" / "ai-usage" / "status.json"
ALL_SERVICES = ("claude", "codex", "gemini")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_valid_percent(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(val) and 0.0 <= val <= 100.0


def validate_usage_bucket(bucket: Any, require_group: bool = False) -> bool:
    if not isinstance(bucket, dict):
        return False
    if not isinstance(bucket.get("label"), str) or not bucket["label"].strip():
        return False
    if not _is_valid_percent(bucket.get("usedPercent")):
        return False
    if not _is_valid_percent(bucket.get("remainingPercent")):
        return False
    reset_at = bucket.get("resetAt")
    if reset_at is not None and not isinstance(reset_at, str):
        return False
    reset_raw = bucket.get("resetAtRaw")
    if reset_raw is not None and not isinstance(reset_raw, str):
        return False
    if require_group and (not isinstance(bucket.get("group"), str) or not bucket["group"].strip()):
        return False
    return True


def validate_service_record(record: Any) -> bool:
    if not isinstance(record, dict):
        return False
    if record.get("service") not in ALL_SERVICES:
        return False
    if record.get("status") not in ("ok", "stale", "error"):
        return False
    for field in ("displayName", "sourceCli", "lastAttemptAt", "usageUrl"):
        if not isinstance(record.get(field), str) or not record[field].strip():
            return False
    if record.get("updatedAt") is not None and not isinstance(record.get("updatedAt"), str):
        return False
    if record.get("plan") is not None and not isinstance(record.get("plan"), str):
        return False
    if record.get("sessionUsage") is not None and not validate_usage_bucket(record.get("sessionUsage")):
        return False
    if record.get("weeklyUsage") is not None and not validate_usage_bucket(record.get("weeklyUsage")):
        return False
    extra = record.get("extraQuotas")
    if extra is not None:
        if not isinstance(extra, list):
            return False
        for item in extra:
            if not validate_usage_bucket(item, require_group=True):
                return False
    err = record.get("error")
    if err is not None:
        if not isinstance(err, dict) or not isinstance(err.get("code"), str) or not isinstance(err.get("message"), str):
            return False
    return True


@contextmanager
def cache_file_lock(output_path: Path) -> Iterator[None]:
    """Acquire an advisory inter-process exclusive lock alongside output_path."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = output_path.parent / f".{output_path.name}.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.chmod(lock_path, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _quarantine_corrupt_cache(path: Path) -> None:
    if not path.exists():
        return
    stamp = f"{int(time.time())}.{os.getpid()}"
    quarantine_path = path.parent / f"status.corrupt.{stamp}.json"
    try:
        raw = path.read_bytes()
        fd = os.open(str(quarantine_path), os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            os.write(fd, raw)
        finally:
            os.close(fd)
        os.chmod(quarantine_path, 0o600)
    except OSError:
        pass


def load_valid_existing_records(path: Path) -> Dict[str, Dict[str, Any]]:
    """Read existing cache safely; quarantine malformed files and keep only valid records."""
    if not path.exists():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        _quarantine_corrupt_cache(path)
        return {}

    if not isinstance(parsed, dict) or not isinstance(parsed.get("services"), list):
        _quarantine_corrupt_cache(path)
        return {}

    valid_map: Dict[str, Dict[str, Any]] = {}
    had_invalid_entry = False
    for item in parsed["services"]:
        if validate_service_record(item):
            valid_map[item["service"]] = sanitize_record(item)
        else:
            had_invalid_entry = True

    if had_invalid_entry:
        _quarantine_corrupt_cache(path)
    return valid_map


def atomic_write_json(path: Path, payload: Dict[str, Any], mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".status.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, str(path))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _has_usage_data(record: Optional[Dict[str, Any]]) -> bool:
    if not record or not isinstance(record, dict):
        return False
    return bool(record.get("sessionUsage") or record.get("weeklyUsage") or record.get("extraQuotas"))


def _stamp_bucket(bucket: Dict[str, Any], updated_at: Optional[str], stale: bool) -> Dict[str, Any]:
    stamped = dict(bucket)
    stamped["updatedAt"] = stamped.get("updatedAt") if stale and stamped.get("updatedAt") else updated_at
    stamped["stale"] = stale
    return stamped


def merge_service_result(
    new_record: Dict[str, Any],
    existing_record: Optional[Dict[str, Any]],
    now_iso: str,
) -> Dict[str, Any]:
    """Merge a new collection attempt with prior cached usage, preserving stale buckets/records."""
    cleaned_new = sanitize_record(new_record)

    if cleaned_new.get("status") == "ok":
        merged = dict(cleaned_new)
        existing_updated_at = existing_record.get("updatedAt") if isinstance(existing_record, dict) else None

        if merged.get("sessionUsage"):
            merged["sessionUsage"] = _stamp_bucket(merged["sessionUsage"], now_iso, stale=False)
        elif isinstance(existing_record, dict) and isinstance(existing_record.get("sessionUsage"), dict):
            prev_sess = existing_record["sessionUsage"]
            merged["sessionUsage"] = _stamp_bucket(
                prev_sess,
                prev_sess.get("updatedAt") or existing_updated_at,
                stale=True,
            )

        if merged.get("weeklyUsage"):
            merged["weeklyUsage"] = _stamp_bucket(merged["weeklyUsage"], now_iso, stale=False)
        elif isinstance(existing_record, dict) and isinstance(existing_record.get("weeklyUsage"), dict):
            prev_week = existing_record["weeklyUsage"]
            merged["weeklyUsage"] = _stamp_bucket(
                prev_week,
                prev_week.get("updatedAt") or existing_updated_at,
                stale=True,
            )

        if merged.get("extraQuotas"):
            merged["extraQuotas"] = [_stamp_bucket(q, now_iso, stale=False) for q in merged["extraQuotas"]]
        elif isinstance(existing_record, dict) and isinstance(existing_record.get("extraQuotas"), list):
            merged["extraQuotas"] = [
                _stamp_bucket(q, q.get("updatedAt") or existing_updated_at, stale=True)
                for q in existing_record["extraQuotas"]
                if isinstance(q, dict)
            ]

        primary = (
            merged["sessionUsage"]
            if (merged.get("sessionUsage") and (merged["sessionUsage"].get("resetAt") or merged["sessionUsage"].get("resetAtRaw")))
            else merged.get("weeklyUsage")
        )
        merged["resetAt"] = primary.get("resetAt") if isinstance(primary, dict) else None
        merged["resetAtRaw"] = primary.get("resetAtRaw") if isinstance(primary, dict) else None
        merged["updatedAt"] = now_iso
        merged["lastAttemptAt"] = now_iso
        merged["error"] = None
        return sanitize_record(merged)

    if _has_usage_data(existing_record):
        assert existing_record is not None
        existing_updated_at = existing_record.get("updatedAt")
        sess = (
            _stamp_bucket(
                existing_record["sessionUsage"],
                existing_record["sessionUsage"].get("updatedAt") or existing_updated_at,
                stale=True,
            )
            if isinstance(existing_record.get("sessionUsage"), dict)
            else None
        )
        week = (
            _stamp_bucket(
                existing_record["weeklyUsage"],
                existing_record["weeklyUsage"].get("updatedAt") or existing_updated_at,
                stale=True,
            )
            if isinstance(existing_record.get("weeklyUsage"), dict)
            else None
        )
        extras = [
            _stamp_bucket(q, q.get("updatedAt") or existing_updated_at, stale=True)
            for q in (existing_record.get("extraQuotas") or [])
            if isinstance(q, dict)
        ]
        merged = {
            "service": cleaned_new["service"],
            "displayName": existing_record.get("displayName") or cleaned_new["displayName"],
            "sourceCli": existing_record.get("sourceCli") or cleaned_new["sourceCli"],
            "plan": existing_record.get("plan") or cleaned_new.get("plan"),
            "status": "stale",
            "sessionUsage": sess,
            "weeklyUsage": week,
            "extraQuotas": extras,
            "resetAt": existing_record.get("resetAt"),
            "resetAtRaw": existing_record.get("resetAtRaw"),
            "updatedAt": existing_updated_at,
            "lastAttemptAt": now_iso,
            "error": cleaned_new.get("error"),
            "usageUrl": cleaned_new["usageUrl"],
            "rawSnippet": cleaned_new.get("rawSnippet") or existing_record.get("rawSnippet") or "",
        }
        return sanitize_record(merged)

    merged = dict(cleaned_new)
    merged["status"] = "error"
    merged["updatedAt"] = existing_record.get("updatedAt") if isinstance(existing_record, dict) else None
    merged["lastAttemptAt"] = now_iso
    return sanitize_record(merged)


def resolve_claude_workdir(
    workdir: Optional[str] = None,
    claude_json_path: Optional[Path] = None,
) -> str:
    """Resolve an existing trusted working directory for Claude CLI without modifying config."""
    if workdir:
        expanded = os.path.expanduser(workdir)
        if os.path.isdir(expanded):
            return expanded

    cfg_path = claude_json_path or (Path.home() / ".claude.json")
    trusted_dirs: List[str] = []
    try:
        if cfg_path.exists():
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            projects = data.get("projects")
            if isinstance(projects, dict):
                for proj_path, meta in projects.items():
                    if (
                        isinstance(proj_path, str)
                        and isinstance(meta, dict)
                        and meta.get("hasTrustDialogAccepted") is True
                        and os.path.isdir(proj_path)
                    ):
                        trusted_dirs.append(proj_path)
    except Exception:
        trusted_dirs = []

    try:
        cwd_now = os.getcwd()
    except OSError:
        cwd_now = ""

    if trusted_dirs:
        if cwd_now and os.path.isdir(cwd_now):
            if cwd_now in trusted_dirs:
                return cwd_now
            cwd_real = os.path.realpath(cwd_now)
            for trusted in trusted_dirs:
                if os.path.realpath(trusted) == cwd_real:
                    return trusted

        home_resolved = Path.home().resolve()

        def _sort_key(path_str: str) -> tuple:
            is_scratch = "Library/Application Support/Claude/scratch-workspaces" in path_str
            try:
                Path(path_str).resolve().relative_to(home_resolved)
                not_under_home = False
            except ValueError:
                not_under_home = True
            return (is_scratch, not_under_home, len(Path(path_str).parts), path_str)

        return sorted(trusted_dirs, key=_sort_key)[0]

    if cwd_now and cwd_now != "/" and os.path.isdir(cwd_now):
        return cwd_now
    return str(Path.home())


def _read_claude_fallback_plan() -> Optional[str]:
    claude_json = Path.home() / ".claude.json"
    try:
        if not claude_json.exists():
            return None
        data = json.loads(claude_json.read_text(encoding="utf-8"))
        oauth = data.get("oauthAccount")
        if isinstance(oauth, dict):
            org_type = oauth.get("organizationType")
            if org_type == "claude_pro":
                return "Claude Pro"
            if org_type == "claude_max":
                return "Claude Max"
            if isinstance(org_type, str) and org_type:
                return org_type
    except Exception:
        pass
    return None


def collect_claude(
    timeout_sec: float = 15.0,
    bin_override: Optional[str] = None,
    workdir: Optional[str] = None,
) -> Dict[str, Any]:
    binary = resolve_binary("claude", override=bin_override or os.environ.get("AI_USAGE_CLAUDE_BIN"))
    if not binary:
        return _error_record(
            "claude",
            "CLI_NOT_FOUND",
            "claude CLI が見つかりません。PATH または設定を確認してください。",
            "",
        )

    cwd = resolve_claude_workdir(workdir=workdir or os.environ.get("AI_USAGE_CLAUDE_WORKDIR"))
    fallback_plan = _read_claude_fallback_plan()
    auth_status: Optional[Dict[str, Any]] = None
    env = build_child_env(binary)

    try:
        _, stdout, stderr = run_short_command([binary, "auth", "status"], env=env, timeout_sec=5.0)
        raw_auth = (stdout or stderr or "").strip()
        if raw_auth.startswith("{"):
            auth_status = json.loads(raw_auth)
    except Exception:
        auth_status = None

    if auth_status and auth_status.get("loggedIn") is False:
        return parse_claude_usage(
            "Auth status: loggedIn=false (claude auth login required)",
            auth_status=auth_status,
            fallback_plan=fallback_plan,
        )

    try:
        run_res = run_pty_command(
            [binary],
            slash_cmd="/usage",
            cwd=cwd,
            timeout_sec=timeout_sec,
            rows=55,
            cols=120,
            min_boot_wait_sec=2.5,
            ready_pred=lambda s: "Claude Code" in s or "❯" in s or "/effort" in s,
            blocking_pred=lambda s: "do you trust the files" in s.lower() or "trust this folder" in s.lower(),
            complete_pred=lambda s: (
                "Current session" in s
                and "Current week" in s
                and s.count("%") >= 2
                and ("Resets" in s or "Esc to cancel" in s)
            ),
            partial_pred=lambda s: (
                ("Current session" in s or "Current week" in s)
                and "%" in s
                and ("Resets" in s or "Esc to cancel" in s)
            ),
            post_slash_settle_sec=1.5,
            partial_settle_sec=2.5,
        )
    except Exception as exc:
        return _error_record(
            "claude",
            "EXECUTION_ERROR",
            f"Claude Code CLI の実行中にエラーが発生しました ({type(exc).__name__})。Raw Log を確認してください。",
            str(exc),
            plan=fallback_plan,
        )

    parsed = parse_claude_usage(run_res.screen, auth_status=auth_status, fallback_plan=fallback_plan)
    if run_res.timed_out and parsed["status"] != "ok" and parsed["error"]["code"] == "PARSE_ERROR":
        return _error_record(
            "claude",
            "TIMEOUT",
            f"claude /usage が {timeout_sec:.0f} 秒以内に完了しませんでした。",
            run_res.screen,
            plan=parsed.get("plan"),
        )
    return parsed


def collect_codex(
    timeout_sec: float = 15.0,
    bin_override: Optional[str] = None,
    workdir: Optional[str] = None,
) -> Dict[str, Any]:
    binary = resolve_binary("codex", override=bin_override or os.environ.get("AI_USAGE_CODEX_BIN"))
    if not binary:
        return _error_record(
            "codex",
            "CLI_NOT_FOUND",
            "codex CLI が見つかりません。PATH または設定を確認してください。",
            "",
        )

    cwd = os.path.expanduser(workdir) if workdir else os.getcwd()
    if not os.path.isdir(cwd):
        cwd = str(Path.home())

    cmd = [
        binary,
        "--no-alt-screen",
        "--no-daemon",
        "-c",
        "check_for_update_on_startup=false",
    ]
    try:
        run_res = run_pty_command(
            cmd,
            slash_cmd="/status",
            cwd=cwd,
            timeout_sec=timeout_sec,
            rows=55,
            cols=120,
            min_boot_wait_sec=2.5,
            ready_pred=lambda s: "OpenAI Codex" in s and ("Context" in s or "Heads up" in s or "for shortcuts" in s),
            blocking_pred=lambda s: "Trust this folder?" in s or "Trust and continue" in s,
            complete_pred=lambda s: "5h limit:" in s and "Weekly limit:" in s and s.count("%") >= 2,
            partial_pred=lambda s: ("5h limit:" in s or "Weekly limit:" in s) and "%" in s,
            retry_slash_pred=lambda s: "5h limit:" not in s and "Weekly limit:" not in s,
            retry_delay_sec=2.5,
            post_slash_settle_sec=1.5,
            partial_settle_sec=2.5,
        )
    except Exception as exc:
        return _error_record(
            "codex",
            "EXECUTION_ERROR",
            f"Codex CLI の実行中にエラーが発生しました ({type(exc).__name__})。Raw Log を確認してください。",
            str(exc),
        )

    parsed = parse_codex_status(run_res.screen)
    if run_res.timed_out and parsed["status"] != "ok" and parsed["error"]["code"] == "PARSE_ERROR":
        return _error_record(
            "codex",
            "TIMEOUT",
            f"codex /status が {timeout_sec:.0f} 秒以内に完了しませんでした。",
            run_res.screen,
            plan=parsed.get("plan"),
        )
    return parsed


def collect_gemini(timeout_sec: float = 15.0, bin_override: Optional[str] = None) -> Dict[str, Any]:
    binary = resolve_binary("agy", override=bin_override or os.environ.get("AI_USAGE_AGY_BIN"))
    if not binary:
        return _error_record(
            "gemini",
            "CLI_NOT_FOUND",
            "Antigravity CLI (agy) が見つかりません。PATH または設定を確認してください。",
            "",
        )

    try:
        run_res = run_pty_command(
            [binary],
            slash_cmd="/usage",
            timeout_sec=timeout_sec,
            rows=60,
            cols=120,
            min_boot_wait_sec=2.5,
            ready_pred=lambda s: "Antigravity CLI" in s and ("? for shortcuts" in s or "Auto mode:" in s),
            blocking_pred=lambda s: "Opening authentication page" in s or "Do you want to continue?" in s,
            complete_pred=lambda s: (
                "Models & Quota" in s
                and "GEMINI MODELS" in s
                and "Weekly Limit Remaining" in s
                and "Five Hour Limit Remaining" in s
                and s.count("%") >= 2
                and ("esc Close" in s or (s.count("Refreshes in") + s.count("Quota available")) >= 2)
            ),
            partial_pred=lambda s: "Models & Quota" in s and "%" in s,
            post_slash_settle_sec=1.8,
            partial_settle_sec=2.5,
        )
    except Exception as exc:
        return _error_record(
            "gemini",
            "EXECUTION_ERROR",
            f"Antigravity CLI (agy) の実行中にエラーが発生しました ({type(exc).__name__})。Raw Log を確認してください。",
            str(exc),
        )

    parsed = parse_agy_usage(run_res.screen)
    if run_res.timed_out and parsed["status"] != "ok" and parsed["error"]["code"] == "PARSE_ERROR":
        return _error_record(
            "gemini",
            "TIMEOUT",
            f"agy /usage が {timeout_sec:.0f} 秒以内に完了しませんでした。",
            run_res.screen,
            plan=parsed.get("plan"),
        )
    return parsed


def collect_services(
    services: List[str],
    output_path: Path,
    timeout_sec: float = 15.0,
    codex_workdir: Optional[str] = None,
    claude_workdir: Optional[str] = None,
) -> Dict[str, Any]:
    started = time.monotonic()

    collectors = {
        "claude": lambda: collect_claude(timeout_sec=timeout_sec, workdir=claude_workdir),
        "codex": lambda: collect_codex(timeout_sec=timeout_sec, workdir=codex_workdir),
        "gemini": lambda: collect_gemini(timeout_sec=timeout_sec),
    }

    results: Dict[str, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=len(services)) as pool:
        futures = {svc: pool.submit(collectors[svc]) for svc in services}
        for svc, fut in futures.items():
            try:
                results[svc] = fut.result()
            except Exception as exc:
                results[svc] = _error_record(
                    svc,
                    "EXECUTION_ERROR",
                    f"{svc} の収集中に予期しないエラーが発生しました ({type(exc).__name__})。Raw Log を確認してください。",
                    sanitize_snippet(str(exc)),
                )

    if SHUTDOWN_EVENT.is_set():
        terminate_all_active_pgids()
        raise InterruptedError("Collector interrupted before writing cache")

    now_iso = utc_now_iso()
    with cache_file_lock(output_path):
        existing_map = load_valid_existing_records(output_path)
        ordered_services: List[Dict[str, Any]] = []
        for svc in ALL_SERVICES:
            if svc in results:
                ordered_services.append(merge_service_result(results[svc], existing_map.get(svc), now_iso))
            elif svc in existing_map:
                ordered_services.append(existing_map[svc])

        duration_ms = int((time.monotonic() - started) * 1000)
        payload: Dict[str, Any] = {
            "schemaVersion": 1,
            "generatedAt": now_iso,
            "collectorDurationMs": duration_ms,
            "services": ordered_services,
        }
        atomic_write_json(output_path, payload)
    return payload


def set_manual_usage(
    output_path: Path,
    service: str,
    session_used: Optional[float] = None,
    weekly_used: Optional[float] = None,
    reset_at: Optional[str] = None,
    plan: Optional[str] = None,
    reference_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    if service not in ALL_SERVICES:
        raise ValueError(f"Unsupported service: {service}")

    now_iso = utc_now_iso()
    meta = SERVICE_METADATA[service]
    session_bucket = (
        _make_bucket("Session limit", session_used, is_remaining=False, reset_at=reset_at, reference_dt=reference_dt)
        if session_used is not None
        else None
    )
    if session_bucket is not None:
        session_bucket["updatedAt"] = now_iso
        session_bucket["stale"] = False

    weekly_bucket = (
        _make_bucket("Weekly limit", weekly_used, is_remaining=False, reset_at=reset_at, reference_dt=reference_dt)
        if weekly_used is not None
        else None
    )
    if weekly_bucket is not None:
        weekly_bucket["updatedAt"] = now_iso
        weekly_bucket["stale"] = False

    primary = session_bucket or weekly_bucket
    manual_record: Dict[str, Any] = sanitize_record(
        {
            "service": service,
            "displayName": meta["displayName"],
            "sourceCli": "manual",
            "plan": plan,
            "status": "ok",
            "sessionUsage": session_bucket,
            "weeklyUsage": weekly_bucket,
            "extraQuotas": [],
            "resetAt": primary.get("resetAt") if primary else None,
            "resetAtRaw": primary.get("resetAtRaw") if primary else None,
            "updatedAt": now_iso,
            "lastAttemptAt": now_iso,
            "error": None,
            "usageUrl": meta["usageUrl"],
            "rawSnippet": "Manually updated via collect_usage.py --set-manual",
        }
    )

    with cache_file_lock(output_path):
        existing_map = load_valid_existing_records(output_path)
        existing_map[service] = manual_record
        ordered = [existing_map[s] for s in ALL_SERVICES if s in existing_map]
        payload: Dict[str, Any] = {
            "schemaVersion": 1,
            "generatedAt": now_iso,
            "collectorDurationMs": 0,
            "services": ordered,
        }
        atomic_write_json(output_path, payload)
    return payload


def _handle_signal(signum: int, _frame: Any) -> None:
    SHUTDOWN_EVENT.set()
    terminate_all_active_pgids()
    raise SystemExit(128 + signum)


def install_signal_handlers() -> None:
    atexit.register(terminate_all_active_pgids)
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Collect AI subscription usage via local CLIs.")
    parser.add_argument(
        "--service",
        action="append",
        choices=ALL_SERVICES,
        help="Target service(s) to collect (repeatable). Defaults to all.",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT_PATH),
        help=f"Output status.json path (default: {DEFAULT_OUTPUT_PATH})",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="Per-CLI PTY timeout in seconds (default: 15)",
    )
    parser.add_argument(
        "--codex-workdir",
        default=os.environ.get("CODEX_WORKDIR") or None,
        help="Trusted working directory for Codex CLI",
    )
    parser.add_argument(
        "--claude-workdir",
        default=os.environ.get("AI_USAGE_CLAUDE_WORKDIR") or None,
        help="Trusted working directory for Claude Code CLI",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print collected status JSON to stdout",
    )
    parser.add_argument(
        "--set-manual",
        choices=ALL_SERVICES,
        help="Manually record usage percentages for a service without altering others",
    )
    parser.add_argument("--session-used", type=float, default=None, help="Manual session used %%")
    parser.add_argument("--weekly-used", type=float, default=None, help="Manual weekly used %%")
    parser.add_argument("--reset-at", default=None, help="Manual reset time string")
    parser.add_argument("--plan", default=None, help="Manual plan label (e.g. Claude Pro)")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    install_signal_handlers()
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    output_path = Path(os.path.expanduser(args.output))

    if args.set_manual:
        if args.session_used is None and args.weekly_used is None:
            parser.error("--set-manual requires --session-used and/or --weekly-used")
        payload = set_manual_usage(
            output_path=output_path,
            service=args.set_manual,
            session_used=args.session_used,
            weekly_used=args.weekly_used,
            reset_at=args.reset_at,
            plan=args.plan,
        )
    else:
        targets = args.service if args.service else list(ALL_SERVICES)
        payload = collect_services(
            services=targets,
            output_path=output_path,
            timeout_sec=max(5.0, args.timeout),
            codex_workdir=args.codex_workdir,
            claude_workdir=args.claude_workdir,
        )

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        summary = ", ".join(f"{s['service']}={s['status']}" for s in payload["services"])
        print(f"Wrote {output_path} ({summary}) in {payload['collectorDurationMs']}ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
