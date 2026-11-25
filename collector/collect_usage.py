#!/usr/bin/env python3
"""Collect subscription usage from Claude Code, Codex CLI, and Antigravity CLI (agy) without PTY."""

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
    _normalize_claude_plan,
    parse_agy_usage,
    parse_claude_usage,
    parse_codex_rate_limits,
    sanitize_record,
)
from collector.process_runner import (
    SHUTDOWN_EVENT,
    build_child_env,
    resolve_binary,
    run_cli_command,
    run_jsonrpc_session,
    terminate_all_active_pgids,
)
from collector.sanitizer import sanitize_snippet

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
    if not _is_valid_percent(bucket.get("usedPercent")) or not _is_valid_percent(bucket.get("remainingPercent")):
        return False
    if bucket.get("resetAt") is not None and not isinstance(bucket.get("resetAt"), str):
        return False
    if bucket.get("resetAtRaw") is not None and not isinstance(bucket.get("resetAtRaw"), str):
        return False
    if bucket.get("updatedAt") is not None and not isinstance(bucket.get("updatedAt"), str):
        return False
    if bucket.get("stale") is not None and not isinstance(bucket.get("stale"), bool):
        return False
    if require_group and (not isinstance(bucket.get("group"), str) or not bucket["group"].strip()):
        return False
    return True


def validate_service_record(record: Any) -> bool:
    if not isinstance(record, dict):
        return False
    svc = record.get("service")
    if svc not in ALL_SERVICES:
        return False
    if record.get("status") not in ("ok", "stale", "error"):
        return False
    for key in ("displayName", "sourceCli", "usageUrl", "lastAttemptAt", "rawSnippet"):
        if not isinstance(record.get(key), str):
            return False
    if record.get("plan") is not None and not isinstance(record.get("plan"), str):
        return False
    if record.get("updatedAt") is not None and not isinstance(record.get("updatedAt"), str):
        return False
    if record.get("resetAt") is not None and not isinstance(record.get("resetAt"), str):
        return False
    if record.get("resetAtRaw") is not None and not isinstance(record.get("resetAtRaw"), str):
        return False
    if record.get("sessionUsage") is not None and not validate_usage_bucket(record["sessionUsage"]):
        return False
    if record.get("weeklyUsage") is not None and not validate_usage_bucket(record["weeklyUsage"]):
        return False
    extra = record.get("extraQuotas")
    if not isinstance(extra, list) or not all(validate_usage_bucket(q, require_group=True) for q in extra):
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
        try:
            os.chmod(lock_path, 0o600)
        except OSError:
            pass
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _quarantine_corrupt_cache(path: Path) -> Optional[Path]:
    if not path.exists():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    corrupt_path = path.parent / f"{path.stem}.corrupt.{stamp}.{os.getpid()}{path.suffix}"
    try:
        os.replace(str(path), str(corrupt_path))
        os.chmod(corrupt_path, 0o600)
        return corrupt_path
    except OSError:
        return None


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


def collect_claude(timeout_sec: float = 15.0, bin_override: Optional[str] = None) -> Dict[str, Any]:
    binary = resolve_binary("claude", override=bin_override or os.environ.get("AI_USAGE_CLAUDE_BIN"))
    if not binary:
        return _error_record(
            "claude",
            "CLI_NOT_FOUND",
            "claude CLI が見つかりません。PATH または設定を確認してください。",
            "",
        )

    env = build_child_env(binary)
    auth_status: Optional[Dict[str, Any]] = None

    try:
        auth_res = run_cli_command([binary, "auth", "status"], env=env, timeout_sec=min(timeout_sec, 5.0), cwd="/")
        raw_auth = (auth_res.stdout or auth_res.stderr or "").strip()
        if raw_auth.startswith("{"):
            parsed_auth = json.loads(raw_auth)
            if isinstance(parsed_auth, dict):
                auth_status = parsed_auth
    except Exception:
        auth_status = None

    plan_hint = _normalize_claude_plan(auth_status)

    if auth_status and auth_status.get("loggedIn") is False:
        return parse_claude_usage(
            "Auth status: loggedIn=false (claude auth login required)",
            auth_status=auth_status,
        )

    try:
        cli_res = run_cli_command(
            [binary, "-p", "/usage", "--output-format", "json", "--no-session-persistence"],
            env=env,
            timeout_sec=timeout_sec,
            cwd="/",
        )
    except Exception as exc:
        return _error_record(
            "claude",
            "EXECUTION_ERROR",
            f"Claude Code CLI の実行中にエラーが発生しました ({type(exc).__name__})。Raw Log を確認してください。",
            str(exc),
            plan=plan_hint,
        )

    output = cli_res.stdout or cli_res.stderr
    if cli_res.timed_out:
        return _error_record(
            "claude",
            "TIMEOUT",
            f"claude -p /usage が {timeout_sec:.0f} 秒以内に完了しませんでした。",
            output,
            plan=plan_hint,
        )
    return parse_claude_usage(output, auth_status=auth_status)


def collect_codex(timeout_sec: float = 15.0, bin_override: Optional[str] = None) -> Dict[str, Any]:
    binary = resolve_binary("codex", override=bin_override or os.environ.get("AI_USAGE_CODEX_BIN"))
    if not binary:
        return _error_record(
            "codex",
            "CLI_NOT_FOUND",
            "codex CLI が見つかりません。PATH または設定を確認してください。",
            "",
        )

    env = build_child_env(binary)
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "raycast-usage-dashboard", "version": "1.0.0"}},
        },
        {"jsonrpc": "2.0", "method": "initialized", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}},
    ]

    try:
        rpc_res = run_jsonrpc_session(
            [binary, "app-server"],
            messages=messages,
            expect_ids={1, 2},
            env=env,
            timeout_sec=timeout_sec,
            cwd="/",
        )
    except Exception as exc:
        return _error_record(
            "codex",
            "EXECUTION_ERROR",
            f"Codex app-server の実行中にエラーが発生しました ({type(exc).__name__})。Raw Log を確認してください。",
            str(exc),
        )

    if rpc_res.timed_out and 2 not in rpc_res.responses:
        return _error_record(
            "codex",
            "TIMEOUT",
            f"codex app-server が {timeout_sec:.0f} 秒以内に応答しませんでした。",
            rpc_res.stderr,
        )

    target_resp = rpc_res.responses.get(2) or rpc_res.responses.get(1)
    return parse_codex_rate_limits(target_resp, raw_fallback=rpc_res.stderr)


def collect_gemini(timeout_sec: float = 15.0, bin_override: Optional[str] = None) -> Dict[str, Any]:
    binary = resolve_binary("agy", override=bin_override or os.environ.get("AI_USAGE_AGY_BIN"))
    if not binary:
        return _error_record(
            "gemini",
            "CLI_NOT_FOUND",
            "Antigravity CLI (agy) が見つかりません。PATH または設定を確認してください。",
            "",
        )

    env = build_child_env(binary)
    try:
        cli_res = run_cli_command(
            [binary, "-p", "/usage"],
            env=env,
            timeout_sec=timeout_sec,
            cwd="/",
        )
    except Exception as exc:
        return _error_record(
            "gemini",
            "EXECUTION_ERROR",
            f"Antigravity CLI (agy) の実行中にエラーが発生しました ({type(exc).__name__})。Raw Log を確認してください。",
            str(exc),
        )

    output = cli_res.stdout or cli_res.stderr
    if cli_res.timed_out:
        return _error_record(
            "gemini",
            "TIMEOUT",
            f"agy -p /usage が {timeout_sec:.0f} 秒以内に完了しませんでした。",
            output,
        )
    return parse_agy_usage(output)


def collect_services(
    services: List[str],
    output_path: Path,
    timeout_sec: float = 15.0,
) -> Dict[str, Any]:
    started = time.monotonic()

    collectors = {
        "claude": lambda: collect_claude(timeout_sec=timeout_sec),
        "codex": lambda: collect_codex(timeout_sec=timeout_sec),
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
    parser = argparse.ArgumentParser(description="Collect AI subscription usage via local CLIs without PTY.")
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
        help="Per-CLI timeout in seconds (default: 15)",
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
        )

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        summary = ", ".join(f"{s['service']}={s['status']}" for s in payload["services"])
        print(f"Wrote {output_path} ({summary}) in {payload['collectorDurationMs']}ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
