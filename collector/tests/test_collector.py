import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from collector.collect_usage import (
    atomic_write_json,
    merge_service_result,
    set_manual_usage,
)
from collector.pty_runner import resolve_binary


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


if __name__ == "__main__":
    unittest.main()
