import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from collector.parsers import parse_agy_usage, parse_claude_usage, parse_codex_status
from collector.time_utils import normalize_reset_at
from collector.vt_screen import render_vt_screen, sanitize_snippet

REF_DT = datetime(2026, 11, 24, 1, 0, tzinfo=ZoneInfo("Asia/Tokyo"))


class TestVTScreenAndSanitize(unittest.TestCase):
    def test_cursor_forward_preserves_spaces(self):
        raw = "\x1b[2J\x1b[HWelcome\x1b[1Cto\x1b[1CClaude\x1b[1CCode"
        rendered = render_vt_screen(raw, rows=10, cols=80)
        self.assertIn("Welcome to Claude Code", rendered)

    def test_cursor_positioning_and_line_clear(self):
        raw = "\x1b[1;1HOld Line Content\x1b[1;5H\x1b[0KNew\x1b[2;1HSecond\x1b[2K\x1b[2;1HCleaned"
        rendered = render_vt_screen(raw, rows=10, cols=80)
        lines = rendered.splitlines()
        self.assertEqual(lines[0], "Old New")
        self.assertEqual(lines[1], "Cleaned")

    def test_osc_and_charset_sequences_stripped(self):
        raw = "\x1b]0;Window Title\x07\x1b(B\x1b[?25lHello\x1b[1CWorld\x1b[?25h\x1b]8;;https://example.com\x1b\\Link\x1b]8;;\x1b\\"
        rendered = render_vt_screen(raw, rows=10, cols=80)
        self.assertIn("Hello WorldLink", rendered)
        self.assertNotIn("Window Title", rendered)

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

    def test_sanitize_snippet_truncates_to_max_len(self):
        long_text = "x" * 5000
        sanitized = sanitize_snippet(long_text, max_len=2500)
        self.assertLessEqual(len(sanitized), 2500)

    def test_sanitize_snippet_redacts_wrapped_tokens_across_120_cols(self):
        tok_ant = "sk-ant-" + "api03-" + ("A1b2C3d4E5" * 12)
        wrapped_ant = tok_ant[:115] + "\n" + tok_ant[115:]
        opaque_tok = "tok_live_" + ("Z9y8X7w6V5" * 13)
        wrapped_opaque = "API Key: " + opaque_tok[:110] + "\n" + opaque_tok[110:]
        raw = (
            f"Bearer {wrapped_ant}\n"
            f"{wrapped_opaque}\n"
            "Auth token: none\n"
            "5h limit: [██████████] 50% left\n"
        )
        sanitized = sanitize_snippet(raw, max_len=2500)
        self.assertNotIn(tok_ant[115:], sanitized)
        self.assertNotIn(opaque_tok[110:], sanitized)
        self.assertNotIn("sk-ant-", sanitized)
        self.assertIn("Auth token: none", sanitized)
        self.assertIn("5h limit:", sanitized)


class TestTimeNormalization(unittest.TestCase):
    def test_normalize_reset_at_formats_and_unknowns(self):
        self.assertEqual(
            normalize_reset_at("in 3h", REF_DT),
            "2026-11-24T04:00:00+09:00",
        )
        self.assertEqual(
            normalize_reset_at("Refreshes in 4h 58m", REF_DT),
            "2026-11-24T05:58:00+09:00",
        )
        self.assertEqual(
            normalize_reset_at("in 2 hours 54 minutes", REF_DT),
            "2026-11-24T03:54:00+09:00",
        )
        # 02:00 after 01:00 -> same day; 00:30 after 01:00 -> next day
        self.assertEqual(
            normalize_reset_at("02:00", REF_DT),
            "2026-11-24T02:00:00+09:00",
        )
        self.assertEqual(
            normalize_reset_at("00:30", REF_DT),
            "2026-11-25T00:30:00+09:00",
        )
        self.assertEqual(
            normalize_reset_at("17:55 on 26 Nov", REF_DT),
            "2026-11-26T17:55:00+09:00",
        )
        self.assertEqual(
            normalize_reset_at("Nov 28, 3pm (Asia/Tokyo)", REF_DT),
            "2026-11-28T15:00:00+09:00",
        )
        self.assertEqual(
            normalize_reset_at("Nov 28 at 10:59am (Asia/Tokyo)", REF_DT),
            "2026-11-28T10:59:00+09:00",
        )
        self.assertIsNone(normalize_reset_at("soonish", REF_DT))
        self.assertIsNone(normalize_reset_at("Quota available", REF_DT))


class TestCodexParser(unittest.TestCase):
    def test_parse_codex_live_output(self):
        sample = """
  >_ OpenAI Codex (v0.171.0)
  Visit https://chatgpt.com/settings/usage for up-to-date
  information on rate limits and credits
  Model:               GPT-6.1-Sol (reasoning high, summaries auto)
  Model provider:      openai
  Directory:           ~/workspace/raycast-usage-dashboard
  Account:             user@example.com (Plus)
  ChatGPT workspace:   11111111-2222-3333-4444-555555555555
  Session:             aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee
  5h limit:            [███████░░░░░░░░░░░░░] 35% left (resets 02:00)
  Weekly limit:        [██████████░░░░░░░░░░] 52% left (resets 17:55 on 26 Nov)
"""
        res = parse_codex_status(sample, reference_dt=REF_DT)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["plan"], "Plus")
        self.assertIsNotNone(res["sessionUsage"])
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 35.0)
        self.assertEqual(res["sessionUsage"]["usedPercent"], 65.0)
        self.assertEqual(res["sessionUsage"]["resetAt"], "2026-11-24T02:00:00+09:00")
        self.assertEqual(res["sessionUsage"]["resetAtRaw"], "02:00")
        self.assertIsNotNone(res["weeklyUsage"])
        self.assertEqual(res["weeklyUsage"]["remainingPercent"], 52.0)
        self.assertEqual(res["weeklyUsage"]["usedPercent"], 48.0)
        self.assertEqual(res["weeklyUsage"]["resetAt"], "2026-11-26T17:55:00+09:00")
        self.assertEqual(res["weeklyUsage"]["resetAtRaw"], "17:55 on 26 Nov")
        self.assertEqual(res["resetAt"], "2026-11-24T02:00:00+09:00")
        self.assertEqual(res["resetAtRaw"], "02:00")
        self.assertNotIn("user@example.com", res["rawSnippet"])
        self.assertNotIn("11111111-2222-3333-4444-555555555555", res["rawSnippet"])

    def test_parse_codex_used_percentage_and_decimals(self):
        sample = """
  Account:             dev@example.com (Pro)
  5h limit:            [████░░░░░░░░░░░░░░░░] 18.5% used (resets in 3h 12m)
  Weekly limit:        [██████████████░░░░░░] 70.25% used (resets 09:00 on 30 Nov)
"""
        res = parse_codex_status(sample, reference_dt=REF_DT)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["plan"], "Pro")
        self.assertEqual(res["sessionUsage"]["usedPercent"], 18.5)
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 81.5)
        self.assertEqual(res["sessionUsage"]["resetAt"], "2026-11-24T04:12:00+09:00")
        self.assertEqual(res["sessionUsage"]["resetAtRaw"], "in 3h 12m")
        self.assertEqual(res["weeklyUsage"]["usedPercent"], 70.25)
        self.assertEqual(res["weeklyUsage"]["remainingPercent"], 29.75)

    def test_parse_codex_rate_limit_unavailable_warmup(self):
        sample = """
  >_ OpenAI Codex (v0.171.0)
  Visit https://chatgpt.com/settings/usage for up-to-date
  information on rate limits and credits
  Model:               GPT-6.1-Sol (reasoning high, summaries auto)
  Account:             user@example.com (Plus)
"""
        res = parse_codex_status(sample)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error"]["code"], "RATE_LIMIT_UNAVAILABLE")

    def test_parse_codex_trust_prompt(self):
        sample = """
  Folder access
  /tmp/untrusted
  Trust this folder? Codex can read, edit, and run files here.
  › 1. Trust and continue
    2. Quit
"""
        res = parse_codex_status(sample)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error"]["code"], "TRUST_PROMPT")

    def test_parse_codex_garbage_and_empty_no_crash(self):
        for text in ["", "   \n  ", "random unrelated noise 12345"]:
            res = parse_codex_status(text)
            self.assertEqual(res["status"], "error")
            self.assertEqual(res["error"]["code"], "PARSE_ERROR")


class TestAgyParser(unittest.TestCase):
    def test_parse_agy_live_output(self):
        sample = """
└ Models & Quota
────────────────────────────────────────────────────────────────────────────
  Account: user@example.com
GEMINI MODELS
  Models within this group: Gemini 4 Neon, Gemini 4 Hydrogen, Orchestrator (Neon), Gemini 3.8 Flash
  Weekly Limit Remaining
    [████████████████████████████████████████████████░░] 95.28%
    Refreshes in 135h 20m
  Five Hour Limit Remaining
    [██████████████████████████████████████████████████] 99.45%
    Refreshes in 4h 58m
CLAUDE AND GPT MODELS
  Models within this group: Claude Opus 5.5, Claude Sonnet 5.5, GPT-OSS 120B
  Weekly Limit Remaining
    [██████████████████████████████████████████████████] 100.00%
    Quota available
  Five Hour Limit Remaining
    [██████████████████████████████████████████████████] 100.00%
    Quota available
GEMINI 4 ARGON
  For paid Pro plans, Argon quota is separate.
  Gemini 4 Argon Weekly Limit
    [██████████████████████████████████████████████████] 100.00%
    Quota available
"""
        res = parse_agy_usage(sample, reference_dt=REF_DT)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["plan"], "Antigravity")
        self.assertIsNotNone(res["sessionUsage"])
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 99.45)
        self.assertEqual(res["sessionUsage"]["usedPercent"], 0.55)
        self.assertEqual(res["sessionUsage"]["resetAt"], "2026-11-24T05:58:00+09:00")
        self.assertEqual(res["sessionUsage"]["resetAtRaw"], "Refreshes in 4h 58m")

        self.assertIsNotNone(res["weeklyUsage"])
        self.assertEqual(res["weeklyUsage"]["remainingPercent"], 95.28)
        self.assertEqual(res["weeklyUsage"]["usedPercent"], 4.72)
        self.assertEqual(res["weeklyUsage"]["resetAt"], "2026-11-29T16:20:00+09:00")
        self.assertEqual(res["weeklyUsage"]["resetAtRaw"], "Refreshes in 135h 20m")

        self.assertEqual(res["resetAt"], "2026-11-24T05:58:00+09:00")
        self.assertEqual(res["resetAtRaw"], "Refreshes in 4h 58m")
        self.assertEqual(len(res["extraQuotas"]), 3)
        groups = [q["group"] for q in res["extraQuotas"]]
        self.assertIn("CLAUDE AND GPT MODELS", groups)
        self.assertIn("GEMINI 4 ARGON", groups)
        self.assertNotIn("user@example.com", res["rawSnippet"])

    def test_parse_agy_does_not_promote_other_group_or_steal_next_heading(self):
        # 1) Gemini 5h missing while Claude/GPT 5h is 99% -> sessionUsage must remain None (not 99%)
        # 2) Weekly heading missing percentage before Five Hour Limit 70% -> weeklyUsage must remain None (not 70%)
        sample = """
└ Models & Quota
GEMINI MODELS
  Weekly Limit Remaining
    (loading...)
  Five Hour Limit Remaining
    [██████████████░░░░░░] 70.00%
    Refreshes in 2h 0m
CLAUDE AND GPT MODELS
  Five Hour Limit Remaining
    [███████████████████░] 99.00%
    Quota available
"""
        res = parse_agy_usage(sample, reference_dt=REF_DT)
        self.assertEqual(res["status"], "ok")
        self.assertIsNone(res["weeklyUsage"])
        self.assertIsNotNone(res["sessionUsage"])
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 70.0)

        sample_no_gemini_5h = """
└ Models & Quota
GEMINI MODELS
  Weekly Limit Remaining
    [████████████████░░░░] 80.00%
    Refreshes in 10h 0m
CLAUDE AND GPT MODELS
  Five Hour Limit Remaining
    [███████████████████░] 99.00%
    Quota available
"""
        res2 = parse_agy_usage(sample_no_gemini_5h, reference_dt=REF_DT)
        self.assertEqual(res2["status"], "ok")
        self.assertIsNone(res2["sessionUsage"])
        self.assertEqual(res2["weeklyUsage"]["remainingPercent"], 80.0)
        self.assertEqual(len(res2["extraQuotas"]), 1)
        self.assertEqual(res2["extraQuotas"][0]["group"], "CLAUDE AND GPT MODELS")

        sample_only_claude_group = """
└ Models & Quota
CLAUDE AND GPT MODELS
  Five Hour Limit Remaining
    [███████████████████░] 99.00%
    Quota available
"""
        res3 = parse_agy_usage(sample_only_claude_group, reference_dt=REF_DT)
        self.assertEqual(res3["status"], "error")
        self.assertEqual(res3["error"]["code"], "PARSE_ERROR")

    def test_parse_agy_partial_groups_and_quota_available(self):
        sample = """
└ Models & Quota
  Account: user@example.com
GEMINI MODELS
  Weekly Limit Remaining
    [██████████████████████████████████████████████████] 100.00%
    Quota available
  Five Hour Limit Remaining
    [████████████████████████████████████████░░░░░░░░░░] 80.00%
    Quota available
"""
        res = parse_agy_usage(sample)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 80.0)
        self.assertEqual(res["sessionUsage"]["usedPercent"], 20.0)
        self.assertIsNone(res["sessionUsage"]["resetAt"])
        self.assertEqual(res["weeklyUsage"]["remainingPercent"], 100.0)
        self.assertEqual(res["extraQuotas"], [])

    def test_parse_agy_auth_required(self):
        sample = """
  Welcome to the Antigravity CLI. You are currently not signed in.
  Opening authentication page in your browser.
  Do you want to continue?
"""
        res = parse_agy_usage(sample)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error"]["code"], "AUTH_REQUIRED")

    def test_parse_agy_garbage_and_empty_no_crash(self):
        for text in ["", "   ", "unexpected panel layout"]:
            res = parse_agy_usage(text)
            self.assertEqual(res["status"], "error")
            self.assertEqual(res["error"]["code"], "PARSE_ERROR")


class TestClaudeParser(unittest.TestCase):
    def test_parse_claude_subscription_usage(self):
        sample = """
   Settings  Status   Config   Usage   Stats

   Current session
   ██████████████░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░  28% used
   Resets in 2 hours 54 minutes

   Current week (all models)
   ████████████████████░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░  41% used
   Resets Nov 28, 3pm (Asia/Tokyo)

   Current week (Sonnet only)
   ████░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░░  8% used
   Resets Nov 28, 3pm (Asia/Tokyo)
"""
        res = parse_claude_usage(
            sample,
            auth_status={"loggedIn": True, "subscriptionType": "pro"},
            reference_dt=REF_DT,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["plan"], "Pro")
        self.assertIsNotNone(res["sessionUsage"])
        self.assertEqual(res["sessionUsage"]["usedPercent"], 28.0)
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 72.0)
        self.assertEqual(res["sessionUsage"]["resetAt"], "2026-11-24T03:54:00+09:00")
        self.assertEqual(res["sessionUsage"]["resetAtRaw"], "in 2 hours 54 minutes")

        self.assertIsNotNone(res["weeklyUsage"])
        self.assertEqual(res["weeklyUsage"]["usedPercent"], 41.0)
        self.assertEqual(res["weeklyUsage"]["remainingPercent"], 59.0)
        self.assertEqual(res["weeklyUsage"]["resetAt"], "2026-11-28T15:00:00+09:00")
        self.assertEqual(res["weeklyUsage"]["resetAtRaw"], "Nov 28, 3pm (Asia/Tokyo)")

        self.assertEqual(len(res["extraQuotas"]), 1)
        self.assertEqual(res["extraQuotas"][0]["label"], "Current week (Sonnet only)")
        self.assertEqual(res["extraQuotas"][0]["usedPercent"], 8.0)
        self.assertEqual(res["extraQuotas"][0]["remainingPercent"], 92.0)

    def test_parse_claude_live_v2_output_with_session_cost_above(self):
        sample = """
   Settings  Status   Config   Usage   Stats
   Session
   Total cost:            $0.0000
   Total duration (API):  0s
   Total duration (wall): 3s
   Total code changes:    0 lines added, 0 lines removed
   Usage:                 0 input, 0 output, 0 cache read, 0 cache write
   Current session
                                                      0% used
   Resets 8:49am (Asia/Tokyo)
   Current week (all models)
   █                                                  2% used
   Resets Nov 28 at 10:59am (Asia/Tokyo)
   What's contributing to your usage?
   57%  Turn off ccd_turn when you don't need it
   Esc to cancel
"""
        res = parse_claude_usage(
            sample,
            auth_status={"loggedIn": True, "subscriptionType": "pro"},
            reference_dt=REF_DT,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["plan"], "Pro")
        self.assertIsNotNone(res["sessionUsage"])
        self.assertEqual(res["sessionUsage"]["usedPercent"], 0.0)
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 100.0)
        self.assertEqual(res["sessionUsage"]["resetAt"], "2026-11-24T08:49:00+09:00")
        self.assertEqual(res["sessionUsage"]["resetAtRaw"], "8:49am (Asia/Tokyo)")
        self.assertIsNotNone(res["weeklyUsage"])
        self.assertEqual(res["weeklyUsage"]["usedPercent"], 2.0)
        self.assertEqual(res["weeklyUsage"]["remainingPercent"], 98.0)
        self.assertEqual(res["weeklyUsage"]["resetAt"], "2026-11-28T10:59:00+09:00")
        self.assertEqual(res["weeklyUsage"]["resetAtRaw"], "Nov 28 at 10:59am (Asia/Tokyo)")
        self.assertEqual(res["extraQuotas"], [])

    def test_parse_claude_left_variant_and_no_weekly(self):
        sample = """
   Current session (5-hour window)
   [████████░░░░░░░░░░░░] 60% left
   Resets 4:00pm (Asia/Tokyo)
"""
        res = parse_claude_usage(sample, fallback_plan="Claude Max", reference_dt=REF_DT)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["plan"], "Claude Max")
        self.assertEqual(res["sessionUsage"]["remainingPercent"], 60.0)
        self.assertEqual(res["sessionUsage"]["usedPercent"], 40.0)
        self.assertEqual(res["sessionUsage"]["resetAt"], "2026-11-24T16:00:00+09:00")
        self.assertEqual(res["sessionUsage"]["resetAtRaw"], "4:00pm (Asia/Tokyo)")
        self.assertIsNone(res["weeklyUsage"])

    def test_parse_claude_unauthenticated_session_cost_view(self):
        sample = """
   Settings  Status   Config   Usage   Stats
   Session
   Total cost:            $0.0000
   Total duration (API):  0s
   Total duration (wall): 7s
   Usage:                 0 input, 0 output, 0 cache read, 0 cache write
   Esc to cancel
"""
        res = parse_claude_usage(
            sample,
            auth_status={"loggedIn": False, "authMethod": "none"},
            fallback_plan="Claude Pro",
        )
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error"]["code"], "AUTH_REQUIRED")
        self.assertEqual(res["plan"], "Claude Pro")

    def test_parse_claude_trust_prompt(self):
        sample = """
   Do you trust the files in this folder?
   /Users/aoitan/workspace/raycast-usage-dashboard
   1. Yes, proceed
   2. No, exit
"""
        res = parse_claude_usage(sample)
        self.assertEqual(res["status"], "error")
        self.assertEqual(res["error"]["code"], "TRUST_PROMPT")

    def test_parse_claude_empty_and_garbage_no_crash(self):
        for text in ["", "  \n ", "something unexpected"]:
            res = parse_claude_usage(text)
            self.assertEqual(res["status"], "error")
            self.assertEqual(res["error"]["code"], "PARSE_ERROR")


if __name__ == "__main__":
    unittest.main()
