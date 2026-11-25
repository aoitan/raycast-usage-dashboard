import json
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from collector.parsers import parse_agy_usage, parse_claude_usage, parse_codex_rate_limits
from collector.sanitizer import sanitize_snippet, strip_ansi
from collector.time_utils import normalize_reset_at

REF_DT = datetime(2026, 11, 25, 22, 0, tzinfo=ZoneInfo("Asia/Tokyo"))


class TestSanitizer(unittest.TestCase):
    def test_strip_ansi_removes_escape_sequences(self):
        raw = "\x1b]0;Window Title\x07\x1b[32mOK\x1b[0m\r\nNext Line"
        cleaned = strip_ansi(raw)
        self.assertEqual(cleaned, "OK\nNext Line")
        self.assertNotIn("Window Title", cleaned)

    def test_sanitize_snippet_redacts_secrets_and_pii(self):
        tok_ant = "sk-ant-" + "api03-1234567890abcdef1234567890"
        tok_openai = "sk-proj-" + "abcdefghijklmnopqrstuvwxyz123456"
        tok_google = "AIza" + "SyD1234567890abcdefghijklmnopqrstuvwxyz"
        tok_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc123def456"
        raw = (
            "Account: alice.smith@example.com (Plus)\n"
            "ChatGPT workspace: 11111111-2222-3333-4444-555555555555\n"
            "Session: aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee\n"
            f"Authorization: Bearer {tok_ant}\n"
            f"OpenAI: {tok_openai}\n"
            f"Google: {tok_google}\n"
            f"JWT: {tok_jwt}\n"
        )
        sanitized = sanitize_snippet(raw, max_len=2500)
        self.assertNotIn("alice.smith@example.com", sanitized)
        self.assertNotIn("11111111-2222-3333-4444-555555555555", sanitized)
        self.assertNotIn("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", sanitized)
        self.assertNotIn("sk-ant-" + "api03", sanitized)
        self.assertNotIn("sk-proj-", sanitized)
        self.assertNotIn("AIza" + "Sy", sanitized)
        self.assertNotIn("eyJhbGciOiJIUzI1NiIs", sanitized)
        self.assertIn("[redacted-email]", sanitized)
        self.assertIn("[redacted-token]", sanitized)
        self.assertIn("[redacted-id]", sanitized)

    def test_sanitize_snippet_redacts_wrapped_tokens_across_120_cols(self):
        tok_ant = "sk-ant-" + "api03-" + ("A1b2C3d4E5" * 12)
        wrapped_ant = tok_ant[:115] + "\n" + tok_ant[115:]
        opaque_tok = "tok_live_" + ("Z9y8X7w6V5" * 13)
        wrapped_opaque = "API Key: " + opaque_tok[:110] + "\n" + opaque_tok[110:]
        raw = (
            f"Bearer {wrapped_ant}\n"
            f"{wrapped_opaque}\n"
            "Auth token: none\n"
            "5h limit: 50% left\n"
        )
        sanitized = sanitize_snippet(raw, max_len=2500)
        self.assertNotIn(tok_ant[115:], sanitized)
        self.assertNotIn(opaque_tok[110:], sanitized)
        self.assertNotIn("sk-ant-", sanitized)
        self.assertIn("Auth token: none", sanitized)
        self.assertIn("5h limit: 50% left", sanitized)

    def test_sanitize_snippet_truncates_to_max_len(self):
        long_text = "x" * 5000
        sanitized = sanitize_snippet(long_text, max_len=2500)
        self.assertLessEqual(len(sanitized), 2500)


class TestTimeNormalization(unittest.TestCase):
    def test_normalize_reset_at_formats_and_unknowns(self):
        self.assertEqual(
            normalize_reset_at("in 3h", REF_DT),
            "2026-11-26T01:00:00+09:00",
        )
        self.assertEqual(
            normalize_reset_at("Refreshes in 4h 58m", REF_DT),
            "2026-11-26T02:58:00+09:00",
        )
        self.assertEqual(
            normalize_reset_at("2026-11-30T20:04:15Z", REF_DT),
            "2026-11-30T20:04:15+00:00",
        )
        self.assertEqual(
            normalize_reset_at("2026-12-01 05:04 JST", REF_DT),
            "2026-12-01T05:04:00+09:00",
        )
        self.assertEqual(
            normalize_reset_at("Nov 28 at 10:59am (Asia/Tokyo)", REF_DT),
            "2026-11-28T10:59:00+09:00",
        )
        self.assertEqual(
            normalize_reset_at("17:55 on 26 Nov", REF_DT),
            "2026-11-26T17:55:00+09:00",
        )
        self.assertIsNone(normalize_reset_at("soonish", REF_DT))
        self.assertIsNone(normalize_reset_at("Quota available", REF_DT))


class TestCodexParser(unittest.TestCase):
    def test_parse_codex_rate_limits_ok_and_hides_account_id(self):
        rpc = {
            "id": 2,
            "result": {
                "accountId": "11111111-2222-3333-4444-555555555555",
                "rateLimits": {
                    "limitId": "codex",
                    "limitName": None,
                    "primary": {"usedPercent": 7, "windowDurationMins": 300, "resetsAt": 1795631907},
                    "secondary": {"usedPercent": 55, "windowDurationMins": 10080, "resetsAt": 1795683300},
                    "credits": {"hasCredits": False, "unlimited": False, "balance": "0"},
                    "planType": "plus",
                },
                "rateLimitsByLimitId": {
                    "codex": {
                        "limitId": "codex",
                        "limitName": None,
                        "primary": {"usedPercent": 7, "windowDurationMins": 300, "resetsAt": 1795631907},
                    },
                    "codex_spark": {
                        "limitId": "codex_spark",
                        "limitName": "Codex Spark",
                        "primary": {"usedPercent": 25, "windowDurationMins": 300, "resetsAt": 1795635000},
                    },
                },
            },
        }
        res = parse_codex_rate_limits(rpc, reference_dt=REF_DT)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["plan"], "Plus")
        self.assertEqual(res["sessionUsage"]["label"], "5h limit")
        self.assertEqual(res["sessionUsage"]["usedPercent"], 7.0)
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 93.0)
        self.assertEqual(res["sessionUsage"]["resetAt"], "2026-11-26T03:38:27+09:00")
        self.assertEqual(res["weeklyUsage"]["label"], "Weekly limit")
        self.assertEqual(res["weeklyUsage"]["usedPercent"], 55.0)
        self.assertEqual(res["weeklyUsage"]["remainingPercent"], 45.0)
        self.assertEqual(res["weeklyUsage"]["resetAt"], "2026-11-26T17:55:00+09:00")
        self.assertEqual(len(res["extraQuotas"]), 1)
        self.assertEqual(res["extraQuotas"][0]["group"], "Codex Spark")
        self.assertEqual(res["extraQuotas"][0]["remainingPercent"], 75.0)
        self.assertNotIn("11111111-2222-3333-4444-555555555555", res["rawSnippet"])
        self.assertNotIn("accountId", res["rawSnippet"])

    def test_parse_codex_rate_limits_auth_error(self):
        rpc = {"id": 2, "error": {"code": -32001, "message": "Unauthorized: please run codex login"}}
        res = parse_codex_rate_limits(rpc)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error"]["code"], "AUTH_REQUIRED")

    def test_parse_codex_rate_limits_unavailable_and_none(self):
        res_empty = parse_codex_rate_limits({"id": 2, "result": {"ordinaryUsageAllowed": True}})
        self.assertEqual(res_empty["status"], "error")
        self.assertEqual(res_empty["error"]["code"], "RATE_LIMIT_UNAVAILABLE")

        res_none = parse_codex_rate_limits(None, raw_fallback="not logged in")
        self.assertEqual(res_none["status"], "error")
        self.assertEqual(res_none["error"]["code"], "AUTH_REQUIRED")

        res_garbage = parse_codex_rate_limits(None, raw_fallback="garbage output")
        self.assertEqual(res_garbage["status"], "error")
        self.assertEqual(res_garbage["error"]["code"], "PARSE_ERROR")


class TestAgyParser(unittest.TestCase):
    def test_parse_agy_tsv_and_epoch_zero_reset(self):
        tsv = (
            "Gemini Models\tWeekly Limit Remaining\t75%\t2026-11-30T20:04:15Z\n"
            "Gemini Models\tFive Hour Limit Remaining\t81%\t2026-11-25T15:24:59Z\n"
            "Claude and GPT models\tWeekly Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
            "Claude and GPT models\tFive Hour Limit Remaining\t100%\t1970-01-01T00:00:00Z\n"
        )
        res = parse_agy_usage(tsv, reference_dt=REF_DT)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["plan"], "Antigravity")
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 81.0)
        self.assertEqual(res["sessionUsage"]["usedPercent"], 19.0)
        self.assertEqual(res["sessionUsage"]["resetAt"], "2026-11-25T15:24:59+00:00")
        self.assertEqual(res["weeklyUsage"]["remainingPercent"], 75.0)
        self.assertEqual(res["weeklyUsage"]["resetAt"], "2026-11-30T20:04:15+00:00")
        self.assertEqual(len(res["extraQuotas"]), 2)
        for q in res["extraQuotas"]:
            self.assertEqual(q["group"], "CLAUDE AND GPT MODELS")
            self.assertIsNone(q["resetAt"])
            self.assertEqual(q["resetAtRaw"], "Quota available")

    def test_parse_agy_spaced_table_with_jst_and_epoch_zero(self):
        table = (
            "Quota:\n"
            "Gemini Models          Weekly Limit Remaining     77%   2026-12-01 05:04 JST\n"
            "Gemini Models          Five Hour Limit Remaining  87%   2026-11-26 00:24 JST\n"
            "Claude and GPT models  Weekly Limit Remaining     100%  1970-01-01 09:00 JST\n"
            "Claude and GPT models  Five Hour Limit Remaining  100%  1970-01-01 09:00 JST\n"
        )
        res = parse_agy_usage(table, reference_dt=REF_DT)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 87.0)
        self.assertEqual(res["sessionUsage"]["resetAt"], "2026-11-26T00:24:00+09:00")
        self.assertEqual(res["weeklyUsage"]["remainingPercent"], 77.0)
        self.assertEqual(res["weeklyUsage"]["resetAt"], "2026-12-01T05:04:00+09:00")
        self.assertIsNone(res["extraQuotas"][0]["resetAt"])
        self.assertEqual(res["extraQuotas"][0]["resetAtRaw"], "Quota available")

    def test_parse_agy_does_not_promote_other_group_without_gemini(self):
        tsv = "Claude and GPT models\tFive Hour Limit Remaining\t99%\t2026-11-26T00:00:00Z\n"
        res = parse_agy_usage(tsv, reference_dt=REF_DT)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error"]["code"], "PARSE_ERROR")
        self.assertIsNone(res["sessionUsage"])

    def test_parse_agy_auth_required_and_garbage(self):
        res_auth = parse_agy_usage("Welcome to Antigravity CLI. You are currently not signed in.\n")
        self.assertEqual(res_auth["status"], "error")
        self.assertEqual(res_auth["error"]["code"], "AUTH_REQUIRED")

        res_bad = parse_agy_usage("random invalid stdout")
        self.assertEqual(res_bad["status"], "error")
        self.assertEqual(res_bad["error"]["code"], "PARSE_ERROR")


class TestClaudeParser(unittest.TestCase):
    def test_parse_claude_json_envelope_cuts_off_contributing_and_mcp_lines(self):
        envelope = {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "local_command": "usage",
            "num_turns": 0,
            "result": (
                "You are currently using your subscription to power your Claude Code usage\n\n"
                "Current session: 14% used · resets Nov 25 at 10:50pm (Asia/Tokyo)\n"
                "Current week (all models): 18% used · resets Nov 28 at 11am (Asia/Tokyo)\n\n"
                "What's contributing to your usage?\n"
                "Approximate · sessions on this machine only · shares overlap\n\n"
                "Last 24h · 3 requests · 1 session\n"
                "  87%  See what fills your context · run /context\n"
                "  14%  Turn off ccd_view when you don't need it\n"
                "  Top MCP servers: ccd_view 14%\n"
            ),
        }
        res = parse_claude_usage(
            json.dumps(envelope),
            auth_status={"loggedIn": True, "subscriptionType": "pro"},
            reference_dt=REF_DT,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["plan"], "Pro")
        self.assertEqual(res["sessionUsage"]["usedPercent"], 14.0)
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 86.0)
        self.assertEqual(res["sessionUsage"]["resetAt"], "2026-11-25T22:50:00+09:00")
        self.assertEqual(res["weeklyUsage"]["usedPercent"], 18.0)
        self.assertEqual(res["weeklyUsage"]["remainingPercent"], 82.0)
        self.assertEqual(res["weeklyUsage"]["resetAt"], "2026-11-28T11:00:00+09:00")
        self.assertEqual(res["extraQuotas"], [])
        self.assertNotIn("Top MCP servers", res["rawSnippet"])
        self.assertNotIn("ccd_view", res["rawSnippet"])
        self.assertNotIn("87%", res["rawSnippet"])

    def test_parse_claude_plain_text_and_unauthenticated(self):
        plain = (
            "Current session: 25% left · resets 11:30pm (Asia/Tokyo)\n"
            "Current week (Sonnet only): 10% used · resets Nov 29 at 9am (Asia/Tokyo)\n"
        )
        res = parse_claude_usage(plain, auth_status={"loggedIn": True, "subscriptionType": "max"}, reference_dt=REF_DT)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["plan"], "Max")
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 25.0)
        self.assertEqual(res["sessionUsage"]["resetAt"], "2026-11-25T23:30:00+09:00")
        self.assertIsNone(res["weeklyUsage"])
        self.assertEqual(len(res["extraQuotas"]), 1)
        self.assertEqual(res["extraQuotas"][0]["usedPercent"], 10.0)

        cost_envelope = json.dumps(
            {
                "type": "result",
                "is_error": False,
                "result": "Total cost:            $0.0000\nTotal duration (API):  0s",
            }
        )
        res_unauth = parse_claude_usage(cost_envelope, auth_status={"loggedIn": False})
        self.assertEqual(res_unauth["status"], "error")
        self.assertEqual(res_unauth["error"]["code"], "AUTH_REQUIRED")

    def test_parse_claude_json_error_and_garbage(self):
        err_env = json.dumps({"type": "result", "is_error": True, "result": "Not logged in · Please run /login"})
        res_err = parse_claude_usage(err_env)
        self.assertEqual(res_err["status"], "error")
        self.assertEqual(res_err["error"]["code"], "AUTH_REQUIRED")

        res_bad = parse_claude_usage("")
        self.assertEqual(res_bad["status"], "error")
        self.assertEqual(res_bad["error"]["code"], "PARSE_ERROR")


if __name__ == "__main__":
    unittest.main()
