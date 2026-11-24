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
    collect_services,
    merge_service_result,
    resolve_claude_workdir,
    set_manual_usage,
)
from collector.pty_runner import PtyRunResult, build_child_env, resolve_binary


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

    def test_exception_message_does_not_leak_secret_into_error_message_or_raw_snippet(self):
        secret = "sk-ant-" + "api03-secret1234567890abcdef"
        with patch("collector.collect_usage.resolve_binary", return_value="/usr/bin/true"), patch(
            "collector.collect_usage.run_pty_command",
            side_effect=RuntimeError(f"boom bearer {secret}"),
        ):
            res = collect_codex(timeout_sec=5.0)
            self.assertEqual(res["status"], "error")
            self.assertNotIn(secret, res["error"]["message"])
            self.assertNotIn(secret, res["rawSnippet"])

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
                        "resetAt": "2026-11-24T02:00:00+09:00",
                        "resetAtRaw": "02:00",
                    },
                    "weeklyUsage": None,
                    "extraQuotas": [],
                    "resetAt": "2026-11-24T02:00:00+09:00",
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

    def test_build_child_env_restores_missing_user_logname_and_home(self):
        pw = pwd.getpwuid(os.getuid())
        with patch.dict(os.environ, {"PATH": "/usr/bin"}, clear=True):
            env = build_child_env("/opt/homebrew/bin/claude")
            self.assertEqual(env["USER"], pw.pw_name)
            self.assertEqual(env["LOGNAME"], pw.pw_name)
            self.assertEqual(env["HOME"], pw.pw_dir)
            self.assertTrue(env["USER"])

        with patch.dict(os.environ, {"PATH": "/usr/bin", "USER": "", "LOGNAME": "", "HOME": ""}, clear=True):
            env_empty = build_child_env("/opt/homebrew/bin/claude")
            self.assertEqual(env_empty["USER"], pw.pw_name)
            self.assertEqual(env_empty["LOGNAME"], pw.pw_name)
            self.assertEqual(env_empty["HOME"], pw.pw_dir)

    def test_resolve_claude_workdir_prefers_existing_non_scratch_trusted_dir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            explicit_dir = root / "explicit"
            workspace = root / "workspace"
            workspace_sub = workspace / "sub"
            scratch = root / "Library" / "Application Support" / "Claude" / "scratch-workspaces" / "s1"
            untrusted = root / "untrusted"
            for d in (explicit_dir, workspace, workspace_sub, scratch, untrusted):
                d.mkdir(parents=True, exist_ok=True)

            claude_json = root / "claude.json"
            claude_json.write_text(
                json.dumps(
                    {
                        "projects": {
                            str(root / "deleted_missing"): {"hasTrustDialogAccepted": True},
                            str(untrusted): {"hasTrustDialogAccepted": False},
                            str(scratch): {"hasTrustDialogAccepted": True},
                            str(workspace_sub): {"hasTrustDialogAccepted": True},
                            str(workspace): {"hasTrustDialogAccepted": True},
                        }
                    }
                ),
                encoding="utf-8",
            )

            self.assertEqual(
                resolve_claude_workdir(workdir=str(explicit_dir), claude_json_path=claude_json),
                str(explicit_dir),
            )

            old_cwd = os.getcwd()
            try:
                os.chdir("/")
                self.assertEqual(
                    resolve_claude_workdir(claude_json_path=claude_json),
                    str(workspace),
                )

                os.chdir(workspace_sub)
                self.assertEqual(
                    resolve_claude_workdir(claude_json_path=claude_json),
                    str(workspace_sub),
                )

                missing_cfg = root / "nonexistent.json"
                os.chdir("/")
                fallback = resolve_claude_workdir(claude_json_path=missing_cfg)
                self.assertNotEqual(fallback, "/")
                self.assertTrue(os.path.isdir(fallback))
            finally:
                os.chdir(old_cwd)

    def test_collect_claude_passes_resolved_workdir_and_user_env(self):
        pw = pwd.getpwuid(os.getuid())
        captured: dict = {}

        def fake_short(cmd, env, timeout_sec=5.0):
            captured["short_cmd"] = cmd
            captured["short_env"] = dict(env)
            return 0, json.dumps({"loggedIn": True, "subscriptionType": "pro"}), ""

        def fake_pty(cmd, slash_cmd, cwd=None, **kwargs):
            captured["pty_cmd"] = cmd
            captured["pty_cwd"] = cwd
            return PtyRunResult(
                screen=(
                    "Current session\n"
                    "[██░░░░░░░░] 12% used\n"
                    "Resets in 2h\n"
                    "Current week (all models)\n"
                    "[████░░░░░░] 25% used\n"
                    "Resets Nov 28 at 11am (Asia/Tokyo)\n"
                ),
                raw_output="",
                timed_out=False,
                blocked=False,
                elapsed_ms=200,
                complete=True,
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            with (
                patch.dict(os.environ, {"PATH": "/usr/bin", "HOME": pw.pw_dir}, clear=True),
                patch("collector.collect_usage.resolve_binary", return_value="/usr/local/bin/claude"),
                patch("collector.collect_usage.resolve_claude_workdir", return_value=tmpdir),
                patch("collector.collect_usage.run_short_command", side_effect=fake_short),
                patch("collector.collect_usage.run_pty_command", side_effect=fake_pty),
            ):
                rec = collect_claude(timeout_sec=10.0)

        self.assertEqual(rec["status"], "ok")
        self.assertEqual(captured["short_env"]["USER"], pw.pw_name)
        self.assertEqual(captured["short_env"]["LOGNAME"], pw.pw_name)
        self.assertEqual(captured["pty_cwd"], tmpdir)


if __name__ == "__main__":
    unittest.main()
