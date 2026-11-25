import json
import os
import pwd
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collector.collect_usage import (
    atomic_write_json,
    collect_claude,
    collect_codex,
    collect_gemini,
    collect_services,
    merge_service_result,
    set_manual_usage,
)
from collector.process_runner import CommandResult, JsonRpcResult, build_child_env, resolve_binary


class TestCollectorLogic(unittest.TestCase):
    def test_merge_service_result_transitions_to_stale_on_error_with_prior_data(self):
        existing = {
            "service": "codex",
            "displayName": "ChatGPT (Codex)",
            "sourceCli": "codex",
            "plan": "Plus",
            "status": "ok",
            "sessionUsage": {
                "label": "5h limit",
                "usedPercent": 65.0,
                "remainingPercent": 35.0,
                "resetAt": "02:00",
            },
            "weeklyUsage": {
                "label": "Weekly limit",
                "usedPercent": 48.0,
                "remainingPercent": 52.0,
                "resetAt": "17:55 on 26 Nov",
            },
            "extraQuotas": [],
            "resetAt": "02:00",
            "updatedAt": "2026-11-23T14:00:00Z",
            "lastAttemptAt": "2026-11-23T14:00:00Z",
            "error": None,
            "usageUrl": "https://chatgpt.com/codex/settings/usage",
            "rawSnippet": "old snippet",
        }
        failed_new = {
            "service": "codex",
            "displayName": "ChatGPT (Codex)",
            "sourceCli": "codex",
            "plan": None,
            "status": "error",
            "sessionUsage": None,
            "weeklyUsage": None,
            "extraQuotas": [],
            "resetAt": None,
            "error": {"code": "TIMEOUT", "message": "タイムアウトしました"},
            "usageUrl": "https://chatgpt.com/codex/settings/usage",
            "rawSnippet": "timeout log",
        }
        merged = merge_service_result(failed_new, existing, "2026-11-23T15:00:00Z")
        self.assertEqual(merged["status"], "stale")
        self.assertEqual(merged["sessionUsage"]["remainingPercent"], 35.0)
        self.assertEqual(merged["weeklyUsage"]["remainingPercent"], 52.0)
        self.assertEqual(merged["plan"], "Plus")
        self.assertEqual(merged["updatedAt"], "2026-11-23T14:00:00Z")
        self.assertEqual(merged["lastAttemptAt"], "2026-11-23T15:00:00Z")
        self.assertEqual(merged["error"]["code"], "TIMEOUT")
        self.assertEqual(merged["rawSnippet"], "timeout log")

    def test_merge_service_result_stays_error_without_prior_data(self):
        failed_new = {
            "service": "claude",
            "displayName": "Claude Code",
            "sourceCli": "claude",
            "plan": "Claude Pro",
            "status": "error",
            "sessionUsage": None,
            "weeklyUsage": None,
            "extraQuotas": [],
            "resetAt": None,
            "error": {"code": "AUTH_REQUIRED", "message": "未ログインです"},
            "usageUrl": "https://claude.ai/settings/usage",
            "rawSnippet": "not logged in",
        }
        merged = merge_service_result(failed_new, None, "2026-11-23T15:00:00Z")
        self.assertEqual(merged["status"], "error")
        self.assertIsNone(merged["updatedAt"])
        self.assertEqual(merged["lastAttemptAt"], "2026-11-23T15:00:00Z")

    def test_atomic_write_json_sets_0600_permissions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "nested" / "status.json"
            payload = {"schemaVersion": 1, "services": []}
            atomic_write_json(target, payload)
            self.assertTrue(target.exists())
            loaded = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(loaded, payload)
            mode = stat.S_IMODE(os.stat(target).st_mode)
            self.assertEqual(mode, 0o600)

    def test_set_manual_usage_preserves_other_services(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "status.json"
            initial = {
                "schemaVersion": 1,
                "generatedAt": "2026-11-23T14:00:00Z",
                "collectorDurationMs": 100,
                "services": [
                    {
                        "service": "codex",
                        "displayName": "ChatGPT (Codex)",
                        "sourceCli": "codex",
                        "plan": "Plus",
                        "status": "ok",
                        "sessionUsage": {
                            "label": "5h limit",
                            "usedPercent": 40.0,
                            "remainingPercent": 60.0,
                            "resetAt": "02:00",
                        },
                        "weeklyUsage": None,
                        "extraQuotas": [],
                        "resetAt": "02:00",
                        "updatedAt": "2026-11-23T14:00:00Z",
                        "lastAttemptAt": "2026-11-23T14:00:00Z",
                        "error": None,
                        "usageUrl": "https://chatgpt.com/codex/settings/usage",
                        "rawSnippet": "",
                    }
                ],
            }
            atomic_write_json(target, initial)
            updated = set_manual_usage(
                target,
                service="claude",
                session_used=25.0,
                weekly_used=50.0,
                reset_at="in 3h",
                plan="Claude Pro",
            )
            by_id = {s["service"]: s for s in updated["services"]}
            self.assertIn("codex", by_id)
            self.assertEqual(by_id["codex"]["sessionUsage"]["usedPercent"], 40.0)
            self.assertIn("claude", by_id)
            self.assertEqual(by_id["claude"]["status"], "ok")
            self.assertEqual(by_id["claude"]["sourceCli"], "manual")
            self.assertEqual(by_id["claude"]["sessionUsage"]["usedPercent"], 25.0)
            self.assertEqual(by_id["claude"]["sessionUsage"]["remainingPercent"], 75.0)
            self.assertEqual(by_id["claude"]["weeklyUsage"]["usedPercent"], 50.0)

    def test_resolve_binary_prefers_override_and_highest_nvm_semver(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            override_bin = root / "custom-cli"
            override_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            override_bin.chmod(0o755)
            self.assertEqual(resolve_binary("custom-cli", override=str(override_bin)), str(override_bin))

            v20 = root / "nvm" / "v20.10.0" / "bin"
            v24 = root / "nvm" / "v24.19.0" / "bin"
            v22 = root / "nvm" / "v22.18.0" / "bin"
            for d in (v20, v24, v22):
                d.mkdir(parents=True)
                b = d / "mytool"
                b.write_text("#!/bin/sh\n", encoding="utf-8")
                b.chmod(0o755)

            resolved = resolve_binary(
                "mytool",
                extra_search_dirs=[str(v20), str(v24), str(v22)],
            )
            self.assertEqual(resolved, str(v24 / "mytool"))

    def test_build_child_env_restores_missing_user_logname_and_home(self):
        pw = pwd.getpwuid(os.getuid())
        with patch.dict(os.environ, {"PATH": "/usr/bin"}, clear=True):
            env = build_child_env("/opt/homebrew/bin/claude")
            self.assertEqual(env["USER"], pw.pw_name)
            self.assertEqual(env["LOGNAME"], pw.pw_name)
            self.assertEqual(env["HOME"], pw.pw_dir)
            self.assertEqual(env["NO_COLOR"], "1")

        with patch.dict(os.environ, {"PATH": "/usr/bin", "USER": "", "LOGNAME": "", "HOME": ""}, clear=True):
            env_empty = build_child_env("/opt/homebrew/bin/claude")
            self.assertEqual(env_empty["USER"], pw.pw_name)
            self.assertEqual(env_empty["LOGNAME"], pw.pw_name)
            self.assertEqual(env_empty["HOME"], pw.pw_dir)

    def test_exception_message_does_not_leak_secret_into_error_message_or_raw_snippet(self):
        secret = "sk-ant-" + "api03-secret1234567890abcdef"
        with patch("collector.collect_usage.resolve_binary", return_value="/usr/bin/true"), patch(
            "collector.collect_usage.run_jsonrpc_session",
            side_effect=RuntimeError(f"boom bearer {secret}"),
        ):
            res = collect_codex(timeout_sec=5.0)
            self.assertEqual(res["status"], "error")
            self.assertNotIn(secret, res["error"]["message"])
            self.assertNotIn(secret, res["rawSnippet"])

    def test_collect_claude_non_pty_uses_json_and_root_cwd(self):
        pw = pwd.getpwuid(os.getuid())
        calls = []

        def fake_cli(cmd, env, timeout_sec=15.0, cwd=None):
            calls.append((cmd, dict(env), cwd))
            if cmd[1:3] == ["auth", "status"]:
                return CommandResult(
                    returncode=0,
                    stdout=json.dumps({"loggedIn": True, "subscriptionType": "pro"}),
                    stderr="",
                    timed_out=False,
                    elapsed_ms=50,
                )
            return CommandResult(
                returncode=0,
                stdout=json.dumps(
                    {
                        "type": "result",
                        "is_error": False,
                        "result": (
                            "Current session: 14% used · resets Nov 25 at 10:50pm (Asia/Tokyo)\n"
                            "Current week (all models): 18% used · resets Nov 28 at 11am (Asia/Tokyo)\n"
                        ),
                    }
                ),
                stderr="",
                timed_out=False,
                elapsed_ms=100,
            )

        with (
            patch.dict(os.environ, {"PATH": "/usr/bin", "HOME": pw.pw_dir}, clear=True),
            patch("collector.collect_usage.resolve_binary", return_value="/usr/local/bin/claude"),
            patch("collector.collect_usage.run_cli_command", side_effect=fake_cli),
        ):
            rec = collect_claude(timeout_sec=10.0)

        self.assertEqual(rec["status"], "ok")
        self.assertEqual(rec["plan"], "Pro")
        self.assertEqual(rec["sessionUsage"]["usedPercent"], 14.0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1]["USER"], pw.pw_name)
        self.assertEqual(calls[0][2], "/")
        self.assertIn("--output-format", calls[1][0])
        self.assertIn("--no-session-persistence", calls[1][0])
        self.assertEqual(calls[1][2], "/")

    def test_collect_codex_uses_app_server_jsonrpc_and_handles_timeout(self):
        rpc_ok = JsonRpcResult(
            responses={
                1: {"id": 1, "result": {}},
                2: {
                    "id": 2,
                    "result": {
                        "rateLimits": {
                            "limitId": "codex",
                            "planType": "plus",
                            "primary": {"usedPercent": 7, "windowDurationMins": 300, "resetsAt": 1795631907},
                            "secondary": {"usedPercent": 55, "windowDurationMins": 10080, "resetsAt": 1795683300},
                        }
                    },
                },
            },
            stderr="",
            timed_out=False,
            returncode=0,
            elapsed_ms=120,
        )
        with (
            patch("collector.collect_usage.resolve_binary", return_value="/usr/local/bin/codex"),
            patch("collector.collect_usage.run_jsonrpc_session", return_value=rpc_ok) as mock_rpc,
        ):
            rec = collect_codex(timeout_sec=10.0)

        self.assertEqual(rec["status"], "ok")
        self.assertEqual(rec["sessionUsage"]["remainingPercent"], 93.0)
        self.assertEqual(mock_rpc.call_args.kwargs["cwd"], "/")
        self.assertEqual(mock_rpc.call_args.args[0], ["/usr/local/bin/codex", "app-server"])

        rpc_timeout = JsonRpcResult(responses={1: {"id": 1, "result": {}}}, stderr="", timed_out=True, returncode=None, elapsed_ms=10000)
        with (
            patch("collector.collect_usage.resolve_binary", return_value="/usr/local/bin/codex"),
            patch("collector.collect_usage.run_jsonrpc_session", return_value=rpc_timeout),
        ):
            rec_to = collect_codex(timeout_sec=10.0)
        self.assertEqual(rec_to["status"], "error")
        self.assertEqual(rec_to["error"]["code"], "TIMEOUT")

    def test_collect_gemini_uses_non_pty_usage_command(self):
        agy_ok = CommandResult(
            returncode=0,
            stdout=(
                "Gemini Models\tWeekly Limit Remaining\t75%\t2026-11-30T20:04:15Z\n"
                "Gemini Models\tFive Hour Limit Remaining\t81%\t2026-11-25T15:24:59Z\n"
            ),
            stderr="",
            timed_out=False,
            elapsed_ms=400,
        )
        with (
            patch("collector.collect_usage.resolve_binary", return_value="/usr/local/bin/agy"),
            patch("collector.collect_usage.run_cli_command", return_value=agy_ok) as mock_cli,
        ):
            rec = collect_gemini(timeout_sec=10.0)

        self.assertEqual(rec["status"], "ok")
        self.assertEqual(rec["sessionUsage"]["remainingPercent"], 81.0)
        self.assertEqual(mock_cli.call_args.args[0], ["/usr/local/bin/agy", "-p", "/usage"])
        self.assertEqual(mock_cli.call_args.kwargs["cwd"], "/")

    def test_partial_success_preserves_existing_weekly_bucket_as_stale(self):
        existing = {
            "service": "codex",
            "displayName": "ChatGPT (Codex)",
            "sourceCli": "codex",
            "plan": "Plus",
            "status": "ok",
            "sessionUsage": {
                "label": "5h limit",
                "usedPercent": 40.0,
                "remainingPercent": 60.0,
                "resetAt": "2026-11-24T02:00:00+09:00",
                "resetAtRaw": "02:00",
                "updatedAt": "2026-11-23T14:00:00Z",
                "stale": False,
            },
            "weeklyUsage": {
                "label": "Weekly limit",
                "usedPercent": 50.0,
                "remainingPercent": 50.0,
                "resetAt": "2026-11-26T17:55:00+09:00",
                "resetAtRaw": "17:55 on 26 Nov",
                "updatedAt": "2026-11-23T14:00:00Z",
                "stale": False,
            },
            "extraQuotas": [],
            "resetAt": "2026-11-24T02:00:00+09:00",
            "resetAtRaw": "02:00",
            "updatedAt": "2026-11-23T14:00:00Z",
            "lastAttemptAt": "2026-11-23T14:00:00Z",
            "error": None,
            "usageUrl": "https://chatgpt.com/codex/settings/usage",
            "rawSnippet": "old",
        }
        partial_new = {
            "service": "codex",
            "displayName": "ChatGPT (Codex)",
            "sourceCli": "codex",
            "plan": "Plus",
            "status": "ok",
            "sessionUsage": {
                "label": "5h limit",
                "usedPercent": 65.0,
                "remainingPercent": 35.0,
                "resetAt": "2026-11-24T03:00:00+09:00",
                "resetAtRaw": "03:00",
            },
            "weeklyUsage": None,
            "extraQuotas": [],
            "resetAt": "2026-11-24T03:00:00+09:00",
            "resetAtRaw": "03:00",
            "error": None,
            "usageUrl": "https://chatgpt.com/codex/settings/usage",
            "rawSnippet": "5h only",
        }
        merged = merge_service_result(partial_new, existing, "2026-11-23T15:00:00Z")
        self.assertEqual(merged["status"], "ok")
        self.assertEqual(merged["sessionUsage"]["remainingPercent"], 35.0)
        self.assertFalse(merged["sessionUsage"]["stale"])
        self.assertEqual(merged["sessionUsage"]["updatedAt"], "2026-11-23T15:00:00Z")
        self.assertIsNotNone(merged["weeklyUsage"])
        self.assertEqual(merged["weeklyUsage"]["remainingPercent"], 50.0)
        self.assertTrue(merged["weeklyUsage"]["stale"])
        self.assertEqual(merged["weeklyUsage"]["updatedAt"], "2026-11-23T14:00:00Z")

    def test_corrupted_cache_shapes_quarantined_and_recovered(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            for idx, bad_payload in enumerate(({"services": None}, {"services": [None, {"bad": 1}]})):
                target = root / f"case_{idx}" / "status.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(bad_payload), encoding="utf-8")

                ok_codex = {
                    "service": "codex",
                    "displayName": "ChatGPT (Codex)",
                    "sourceCli": "codex",
                    "plan": "Plus",
                    "status": "ok",
                    "sessionUsage": {
                        "label": "5h limit",
                        "usedPercent": 20.0,
                        "remainingPercent": 80.0,
                        "resetAt": "2026-11-26T02:00:00+09:00",
                        "resetAtRaw": "02:00",
                    },
                    "weeklyUsage": None,
                    "extraQuotas": [],
                    "resetAt": "2026-11-26T02:00:00+09:00",
                    "resetAtRaw": "02:00",
                    "error": None,
                    "usageUrl": "https://chatgpt.com/codex/settings/usage",
                    "rawSnippet": "ok",
                }
                with patch("collector.collect_usage.collect_codex", return_value=ok_codex):
                    res = collect_services(["codex"], target, timeout_sec=5.0)
                self.assertEqual(len(res["services"]), 1)
                self.assertEqual(res["services"][0]["status"], "ok")
                quarantined = list(target.parent.glob("status.corrupt.*.json"))
                self.assertEqual(len(quarantined), 1)


if __name__ == "__main__":
    unittest.main()
