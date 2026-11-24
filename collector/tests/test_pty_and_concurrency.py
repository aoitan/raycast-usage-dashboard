import ast
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from collector.collect_usage import collect_codex
from collector.pty_runner import run_pty_command


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class TestPtyAndConcurrency(unittest.TestCase):
    def test_no_preexec_fn_in_pty_runner(self):
        pty_runner_path = Path(__file__).resolve().parent.parent / "pty_runner.py"
        tree = ast.parse(pty_runner_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "preexec_fn":
                self.fail("preexec_fn must not be used with threads; use start_new_session=True")
        self.assertIn("start_new_session=True", pty_runner_path.read_text(encoding="utf-8"))

    def test_pty_kills_sigterm_ignoring_descendant_after_leader_exits(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            child_pid_file = tmp / "descendant.pid"
            child_script = tmp / "descendant.py"
            leader_script = tmp / "leader.py"

            child_script.write_text(
                "import os, pathlib, signal, sys, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()), encoding='utf-8')\n"
                "time.sleep(30)\n",
                encoding="utf-8",
            )
            leader_script.write_text(
                "import signal, subprocess, sys, time\n"
                "child = subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2]])\n"
                "def _term(signum, frame):\n"
                "    sys.exit(0)\n"
                "signal.signal(signal.SIGTERM, _term)\n"
                "print('READY', flush=True)\n"
                "time.sleep(30)\n",
                encoding="utf-8",
            )

            res = run_pty_command(
                [sys.executable, str(leader_script), str(child_script), str(child_pid_file)],
                slash_cmd="/noop",
                timeout_sec=2.0,
                min_boot_wait_sec=0.3,
                ready_pred=lambda s: "READY" in s,
                done_pred=lambda s: child_pid_file.exists(),
            )
            self.assertTrue(child_pid_file.exists(), f"Descendant did not start: {res.screen!r}")
            descendant_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
            try:
                # Give kernel brief moment after killpg
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline and _pid_alive(descendant_pid):
                    time.sleep(0.05)
                self.assertFalse(_pid_alive(descendant_pid), f"Descendant PID {descendant_pid} survived PTY cleanup")
            finally:
                if _pid_alive(descendant_pid):
                    try:
                        os.kill(descendant_pid, signal.SIGKILL)
                    except OSError:
                        pass

    def test_collector_sigterm_cleans_up_pty_child(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            pid_file = tmp / "fake_codex.pid"
            out_file = tmp / "status.json"

            fake_codex = bin_dir / "codex"
            fake_codex.write_text(
                f"#!{sys.executable}\n"
                "import os, pathlib, signal, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()), encoding='utf-8')\n"
                "print('OpenAI Codex (v0.171.0)', flush=True)\n"
                "time.sleep(30)\n",
                encoding="utf-8",
            )
            fake_codex.chmod(0o755)

            repo_root = Path(__file__).resolve().parent.parent.parent
            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
            env["AI_USAGE_CODEX_BIN"] = str(fake_codex)

            proc = subprocess.Popen(
                [
                    sys.executable,
                    str(repo_root / "collector" / "collect_usage.py"),
                    "--service",
                    "codex",
                    "--output",
                    str(out_file),
                    "--timeout",
                    "15",
                    "--codex-workdir",
                    str(tmp),
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            child_pid = None
            try:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not pid_file.exists():
                    time.sleep(0.05)
                self.assertTrue(pid_file.exists(), "Fake codex did not write PID file")
                child_pid = int(pid_file.read_text(encoding="utf-8").strip())

                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=5.0)

                kill_deadline = time.monotonic() + 1.5
                while time.monotonic() < kill_deadline and _pid_alive(child_pid):
                    time.sleep(0.05)
                self.assertFalse(_pid_alive(child_pid), f"PTY child PID {child_pid} leaked after collector SIGTERM")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2.0)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()
                if child_pid and _pid_alive(child_pid):
                    try:
                        os.kill(child_pid, signal.SIGKILL)
                    except OSError:
                        pass

    def test_concurrent_single_service_updates_do_not_lose_updates(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bin_dir = tmp / "bin"
            bin_dir.mkdir()
            out_file = tmp / "status.json"

            # Initial cache: codex 10% used (90% left), gemini 20% used (80% left)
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
                            "usedPercent": 10.0,
                            "remainingPercent": 90.0,
                            "resetAt": "2026-11-24T02:00:00+09:00",
                            "resetAtRaw": "02:00",
                            "updatedAt": "2026-11-23T14:00:00Z",
                            "stale": False,
                        },
                        "weeklyUsage": None,
                        "extraQuotas": [],
                        "resetAt": "2026-11-24T02:00:00+09:00",
                        "resetAtRaw": "02:00",
                        "updatedAt": "2026-11-23T14:00:00Z",
                        "lastAttemptAt": "2026-11-23T14:00:00Z",
                        "error": None,
                        "usageUrl": "https://chatgpt.com/codex/settings/usage",
                        "rawSnippet": "old codex",
                    },
                    {
                        "service": "gemini",
                        "displayName": "Gemini (Antigravity)",
                        "sourceCli": "agy",
                        "plan": "Antigravity",
                        "status": "ok",
                        "sessionUsage": {
                            "label": "Five Hour Limit Remaining",
                            "usedPercent": 20.0,
                            "remainingPercent": 80.0,
                            "resetAt": "2026-11-23T18:00:00Z",
                            "resetAtRaw": "Refreshes in 4h",
                            "updatedAt": "2026-11-23T14:00:00Z",
                            "stale": False,
                        },
                        "weeklyUsage": None,
                        "extraQuotas": [],
                        "resetAt": "2026-11-23T18:00:00Z",
                        "resetAtRaw": "Refreshes in 4h",
                        "updatedAt": "2026-11-23T14:00:00Z",
                        "lastAttemptAt": "2026-11-23T14:00:00Z",
                        "error": None,
                        "usageUrl": "https://antigravity.google",
                        "rawSnippet": "old gemini",
                    },
                ],
            }
            out_file.write_text(json.dumps(initial), encoding="utf-8")

            # Fake codex and agy both update to 30% used (70% left) with overlapping runtime
            fake_codex = bin_dir / "codex"
            fake_codex.write_text(
                f"#!{sys.executable}\n"
                "import sys, time\n"
                "print('  >_ OpenAI Codex (v0.171.0)', flush=True)\n"
                "print('  Context 100% left', flush=True)\n"
                "time.sleep(0.4)\n"
                "print('  5h limit:            [██████████████░░░░░░] 70% left (resets 02:00)', flush=True)\n"
                "print('  Weekly limit:        [██████████████░░░░░░] 70% left (resets 17:55 on 26 Nov)', flush=True)\n"
                "time.sleep(2.0)\n",
                encoding="utf-8",
            )
            fake_codex.chmod(0o755)

            fake_agy = bin_dir / "agy"
            fake_agy.write_text(
                f"#!{sys.executable}\n"
                "import sys, time\n"
                "print('  Antigravity CLI 1.5.15', flush=True)\n"
                "print('  ? for shortcuts', flush=True)\n"
                "time.sleep(1.2)\n"
                "print('└ Models & Quota', flush=True)\n"
                "print('GEMINI MODELS', flush=True)\n"
                "print('  Weekly Limit Remaining', flush=True)\n"
                "print('    [██████████████░░░░░░] 70.00%', flush=True)\n"
                "print('    Refreshes in 100h 0m', flush=True)\n"
                "print('  Five Hour Limit Remaining', flush=True)\n"
                "print('    [██████████████░░░░░░] 70.00%', flush=True)\n"
                "print('    Refreshes in 4h 0m', flush=True)\n"
                "print('  ↑/↓ Scroll · esc Close', flush=True)\n"
                "time.sleep(2.0)\n",
                encoding="utf-8",
            )
            fake_agy.chmod(0o755)

            repo_root = Path(__file__).resolve().parent.parent.parent
            env = os.environ.copy()
            env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
            env["AI_USAGE_CODEX_BIN"] = str(fake_codex)
            env["AI_USAGE_AGY_BIN"] = str(fake_agy)

            p1 = subprocess.Popen(
                [
                    sys.executable,
                    str(repo_root / "collector" / "collect_usage.py"),
                    "--service",
                    "codex",
                    "--output",
                    str(out_file),
                    "--timeout",
                    "8",
                    "--codex-workdir",
                    str(tmp),
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            p2 = subprocess.Popen(
                [
                    sys.executable,
                    str(repo_root / "collector" / "collect_usage.py"),
                    "--service",
                    "gemini",
                    "--output",
                    str(out_file),
                    "--timeout",
                    "8",
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                p1.wait(timeout=15)
                p2.wait(timeout=15)
            finally:
                for p in (p1, p2):
                    if p.poll() is None:
                        p.kill()
                        p.wait(timeout=2)
                    if p.stdout:
                        p.stdout.close()
                    if p.stderr:
                        p.stderr.close()
            self.assertEqual(p1.returncode, 0)
            self.assertEqual(p2.returncode, 0)

            final_data = json.loads(out_file.read_text(encoding="utf-8"))
            by_svc = {s["service"]: s for s in final_data["services"]}
            self.assertEqual(by_svc["codex"]["sessionUsage"]["usedPercent"], 30.0)
            self.assertEqual(by_svc["gemini"]["sessionUsage"]["usedPercent"], 30.0)

    def test_codex_staged_rendering_waits_for_weekly_limit(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            fake_codex = tmp / "codex"
            fake_codex.write_text(
                f"#!{sys.executable}\n"
                "import sys, termios, time, tty\n"
                "print('  >_ OpenAI Codex (v0.171.0)', flush=True)\n"
                "print('  Context 100% left', flush=True)\n"
                "buf = ''\n"
                "start = time.monotonic()\n"
                "while time.monotonic() - start < 8.0:\n"
                "    ch = sys.stdin.read(1)\n"
                "    if not ch:\n"
                "        break\n"
                "    buf += ch\n"
                "    if '/status' in buf and ('\\r' in ch or '\\n' in ch):\n"
                "        print('  5h limit:            [███████░░░░░░░░░░░░░] 35% left (resets 02:00)', flush=True)\n"
                "        time.sleep(1.3)\n"
                "        print('  Weekly limit:        [██████████░░░░░░░░░░] 52% left (resets 17:55 on 26 Nov)', flush=True)\n"
                "        break\n"
                "time.sleep(3.0)\n",
                encoding="utf-8",
            )
            fake_codex.chmod(0o755)

            res = collect_codex(timeout_sec=10.0, bin_override=str(fake_codex), workdir=str(tmp))
            self.assertEqual(res["status"], "ok")
            self.assertIsNotNone(res["sessionUsage"])
            self.assertIsNotNone(res["weeklyUsage"], f"Weekly limit dropped due to early exit! screen={res['rawSnippet']}")
            self.assertEqual(res["weeklyUsage"]["remainingPercent"], 52.0)


if __name__ == "__main__":
    unittest.main()
