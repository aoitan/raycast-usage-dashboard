#!/usr/bin/env python3
"""Collect subscription usage from Claude Code, Codex CLI, and Antigravity CLI (agy)."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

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
)
from collector.pty_runner import build_child_env, resolve_binary, run_pty_command
from collector.vt_screen import sanitize_snippet

DEFAULT_OUTPUT_PATH = Path.home() / ".cache" / "ai-usage" / "status.json"
ALL_SERVICES = ("claude", "codex", "gemini")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_existing_cache(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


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


def merge_service_result(
    new_record: Dict[str, Any],
    existing_record: Optional[Dict[str, Any]],
    now_iso: str,
) -> Dict[str, Any]:
    """Merge a new collection attempt with prior cached usage, marking stale on failure."""
    if new_record.get("status") == "ok":
        merged = dict(new_record)
        merged["updatedAt"] = now_iso
        merged["lastAttemptAt"] = now_iso
        merged["error"] = None
        return merged

    if _has_usage_data(existing_record):
        assert existing_record is not None
        merged = {
            "service": new_record["service"],
            "displayName": existing_record.get("displayName") or new_record["displayName"],
            "sourceCli": existing_record.get("sourceCli") or new_record["sourceCli"],
            "plan": existing_record.get("plan") or new_record.get("plan"),
            "status": "stale",
            "sessionUsage": existing_record.get("sessionUsage"),
            "weeklyUsage": existing_record.get("weeklyUsage"),
            "extraQuotas": existing_record.get("extraQuotas") or [],
            "resetAt": existing_record.get("resetAt"),
            "updatedAt": existing_record.get("updatedAt"),
            "lastAttemptAt": now_iso,
            "error": new_record.get("error"),
            "usageUrl": new_record["usageUrl"],
            "rawSnippet": new_record.get("rawSnippet") or existing_record.get("rawSnippet") or "",
        }
        return merged

    merged = dict(new_record)
    merged["status"] = "error"
    merged["updatedAt"] = existing_record.get("updatedAt") if isinstance(existing_record, dict) else None
    merged["lastAttemptAt"] = now_iso
    return merged


def _read_claude_fallback_plan() -> Optional[str]:
    claude_json = Path.home() / ".claude.json"
    if not claude_json.exists():
        return None
    try:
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


def collect_claude(timeout_sec: float = 15.0, bin_override: Optional[str] = None) -> Dict[str, Any]:
    binary = resolve_binary("claude", override=bin_override)
    if not binary:
        return _error_record(
            "claude",
            "CLI_NOT_FOUND",
            "claude CLI が見つかりません。PATH または設定を確認してください。",
            "",
        )

    fallback_plan = _read_claude_fallback_plan()
    auth_status: Optional[Dict[str, Any]] = None
    env = build_child_env(binary)

    try:
        proc = subprocess.run(
            [binary, "auth", "status"],
            capture_output=True,
            text=True,
            timeout=5.0,
            env=env,
        )
        raw_auth = (proc.stdout or proc.stderr or "").strip()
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
            timeout_sec=timeout_sec,
            rows=55,
            cols=120,
            min_boot_wait_sec=2.5,
            ready_pred=lambda s: "Claude Code" in s or "❯" in s or "/effort" in s,
            blocking_pred=lambda s: "do you trust the files" in s.lower() or "trust this folder" in s.lower(),
            done_pred=lambda s: (
                ("Current session" in s or "Current week" in s)
                and "%" in s
                and ("Resets" in s or "Esc to cancel" in s)
            ),
            post_slash_settle_sec=2.0,
        )
    except Exception as exc:
        return _error_record(
            "claude",
            "EXECUTION_ERROR",
            f"claude 実行中にエラーが発生しました: {exc}",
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
    binary = resolve_binary("codex", override=bin_override)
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
            min_boot_wait_sec=3.0,
            ready_pred=lambda s: "OpenAI Codex" in s and ("Context" in s or "Heads up" in s or "for shortcuts" in s),
            blocking_pred=lambda s: "Trust this folder?" in s or "Trust and continue" in s,
            done_pred=lambda s: ("5h limit:" in s or "Weekly limit:" in s) and "%" in s,
            retry_slash_pred=lambda s: "5h limit:" not in s and "Weekly limit:" not in s,
            retry_delay_sec=2.5,
            post_slash_settle_sec=1.5,
        )
    except Exception as exc:
        return _error_record(
            "codex",
            "EXECUTION_ERROR",
            f"codex 実行中にエラーが発生しました: {exc}",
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
    binary = resolve_binary("agy", override=bin_override)
    if not binary:
        return _error_record(
            "gemini",
            "CLI_NOT_FOUND",
            "Antigravity CLI (`agy`) が見つかりません。PATH または設定を確認してください。",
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
            done_pred=lambda s: "Models & Quota" in s and "%" in s and ("Refreshes in" in s or "Quota available" in s),
            post_slash_settle_sec=2.0,
        )
    except Exception as exc:
        return _error_record(
            "gemini",
            "EXECUTION_ERROR",
            f"agy 実行中にエラーが発生しました: {exc}",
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
) -> Dict[str, Any]:
    started = time.monotonic()
    existing_doc = read_existing_cache(output_path)
    existing_map: Dict[str, Dict[str, Any]] = {}
    for item in existing_doc.get("services", []):
        if isinstance(item, dict) and item.get("service") in ALL_SERVICES:
            existing_map[item["service"]] = item

    collectors = {
        "claude": lambda: collect_claude(timeout_sec=timeout_sec),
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
                    f"{svc} の収集中に予期しないエラーが発生しました: {exc}",
                    sanitize_snippet(str(exc)),
                )

    now_iso = utc_now_iso()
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
) -> Dict[str, Any]:
    if service not in ALL_SERVICES:
        raise ValueError(f"Unsupported service: {service}")

    existing_doc = read_existing_cache(output_path)
    existing_map: Dict[str, Dict[str, Any]] = {}
    for item in existing_doc.get("services", []):
        if isinstance(item, dict) and item.get("service") in ALL_SERVICES:
            existing_map[item["service"]] = item

    now_iso = utc_now_iso()
    meta = SERVICE_METADATA[service]
    session_bucket = (
        _make_bucket("Session limit", session_used, is_remaining=False, reset_at=reset_at)
        if session_used is not None
        else None
    )
    weekly_bucket = (
        _make_bucket("Weekly limit", weekly_used, is_remaining=False, reset_at=reset_at)
        if weekly_used is not None
        else None
    )

    manual_record: Dict[str, Any] = {
        "service": service,
        "displayName": meta["displayName"],
        "sourceCli": "manual",
        "plan": plan,
        "status": "ok",
        "sessionUsage": session_bucket,
        "weeklyUsage": weekly_bucket,
        "extraQuotas": [],
        "resetAt": reset_at,
        "updatedAt": now_iso,
        "lastAttemptAt": now_iso,
        "error": None,
        "usageUrl": meta["usageUrl"],
        "rawSnippet": "Manually updated via collect_usage.py --set-manual",
    }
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
        )

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        summary = ", ".join(f"{s['service']}={s['status']}" for s in payload["services"])
        print(f"Wrote {output_path} ({summary}) in {payload['collectorDurationMs']}ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
