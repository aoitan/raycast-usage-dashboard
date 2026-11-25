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

from collector.process_runner import run_cli_command, run_jsonrpc_session


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class TestProcessAndConcurrency(unittest.TestCase):
    def test_no_pty_or_preexec_fn_in_collector(self):
        collector_dir = Path(__file__).resolve().parent.parent
        forbidden_imports = {"pty", "termios", "tty"}
        for py_file in sorted(collector_dir.glob("*.py")):
            source = py_file.read_text(encoding="utf-8")
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(
                            alias.name.split(".")[0],
                            forbidden_imports,
                            f"{py_file.name} must not import {alias.name}",
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(
                        node.module.split(".")[0],
                        forbidden_imports,
                        f"{py_file.name} must not import from {node.module}",
                    )
                elif isinstance(node, ast.keyword) and node.arg == "preexec_fn":
                    self.fail(f"{py_file.name} must not use preexec_fn; use start_new_session=True")

        runner_text = (collector_dir / "process_runner.py").read_text(encoding="utf-8")
        self.assertIn("start_new_session=True", runner_text)

    def test_cli_command_kills_sigterm_ignoring_descendant_after_leader_exits(self):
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
                "import pathlib, subprocess, sys, time\n"
                "subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2]])\n"
                "deadline = time.monotonic() + 2.0\n"
                "while time.monotonic() < deadline and not pathlib.Path(sys.argv[2]).exists():\n"
                "    time.sleep(0.02)\n"
                "print('done', flush=True)\n",
                encoding="utf-8",
            )

            res = run_cli_command(
                [sys.executable, str(leader_script), str(child_script), str(child_pid_file)],
                env=os.environ.copy(),
                timeout_sec=3.0,
            )
            self.assertFalse(res.timed_out)
            self.assertTrue(child_pid_file.exists())
            descendant_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
            try:
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline and _pid_alive(descendant_pid):
                    time.sleep(0.05)
                self.assertFalse(_pid_alive(descendant_pid), f"Descendant PID {descendant_pid} survived cleanup")
            finally:
                if _pid_alive(descendant_pid):
                    try:
                        os.kill(descendant_pid, signal.SIGKILL)
                    except OSError:
                        pass

    def test_jsonrpc_session_cleans_up_sigterm_ignoring_descendant(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            child_pid_file = tmp / "rpc_descendant.pid"
            child_script = tmp / "rpc_descendant.py"
            server_script = tmp / "fake_rpc.py"

            child_script.write_text(
                "import os, pathlib, signal, sys, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()), encoding='utf-8')\n"
                "time.sleep(30)\n",
                encoding="utf-8",
            )
            server_script.write_text(
                "import json, subprocess, sys, time\n"
                "subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2]])\n"
                "for line in sys.stdin:\n"
                "    msg = json.loads(line)\n"
                "    mid = msg.get('id')\n"
                "    if mid == 1:\n"
                "        print(json.dumps({'id': 1, 'result': {}}), flush=True)\n"
                "    elif mid == 2:\n"
                "        time.sleep(0.2)\n"
                "        print(json.dumps({'id': 2, 'result': {'rateLimits': {'primary': {'usedPercent': 12}}}}), flush=True)\n"
                "        break\n"
                "time.sleep(10)\n",
                encoding="utf-8",
            )

            res = run_jsonrpc_session(
                [sys.executable, str(server_script), str(child_script), str(child_pid_file)],
                messages=[
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
                    {"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read", "params": {}},
                ],
                expect_ids={1, 2},
                env=os.environ.copy(),
                timeout_sec=5.0,
            )
            self.assertFalse(res.timed_out)
            self.assertIn(2, res.responses)
            self.assertTrue(child_pid_file.exists())
            descendant_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
            try:
                deadline = time.monotonic() + 1.0
                while time.monotonic() < deadline and _pid_alive(descendant_pid):
                    time.sleep(0.05)
                self.assertFalse(_pid_alive(descendant_pid), f"JSON-RPC descendant PID {descendant_pid} survived")
            finally:
                if _pid_alive(descendant_pid):
                    try:
                        os.kill(descendant_pid, signal.SIGKILL)
                    except OSError:
                        pass

    def test_collector_sigterm_cleans_up_child_process(self):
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
                self.assertFalse(_pid_alive(child_pid), f"Child PID {child_pid} leaked after collector SIGTERM")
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
                            "resetAt": "2026-11-26T02:00:00+09:00",
                            "resetAtRaw": "02:00",
                            "updatedAt": "2026-11-23T14:00:00Z",
                            "stale": False,
                        },
                        "weeklyUsage": None,
                        "extraQuotas": [],
                        "resetAt": "2026-11-26T02:00:00+09:00",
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
                            "resetAt": "2026-11-26T04:00:00Z",
                            "resetAtRaw": "2026-11-26T04:00:00Z",
                            "updatedAt": "2026-11-23T14:00:00Z",
                            "stale": False,
                        },
                        "weeklyUsage": None,
                        "extraQuotas": [],
                        "resetAt": "2026-11-26T04:00:00Z",
                        "resetAtRaw": "2026-11-26T04:00:00Z",
                        "updatedAt": "2026-11-23T14:00:00Z",
                        "lastAttemptAt": "2026-11-23T14:00:00Z",
                        "error": None,
                        "usageUrl": "https://antigravity.google",
                        "rawSnippet": "old gemini",
                    },
                ],
            }
            out_file.write_text(json.dumps(initial), encoding="utf-8")

            fake_codex = bin_dir / "codex"
            fake_codex.write_text(
                f"#!{sys.executable}\n"
                "import json, sys, time\n"
                "for line in sys.stdin:\n"
                "    msg = json.loads(line)\n"
                "    mid = msg.get('id')\n"
                "    if mid == 1:\n"
                "        print(json.dumps({'id': 1, 'result': {}}), flush=True)\n"
                "    elif mid == 2:\n"
                "        time.sleep(0.2)\n"
                "        print(json.dumps({'id': 2, 'result': {'rateLimits': {'limitId': 'codex', 'planType': 'plus', 'primary': {'usedPercent': 30, 'windowDurationMins': 300, 'resetsAt': 1795631907}, 'secondary': {'usedPercent': 40, 'windowDurationMins': 10080, 'resetsAt': 1795683300}}}}), flush=True)\n"
                "        break\n",
                encoding="utf-8",
            )
            fake_codex.chmod(0o755)

            fake_agy = bin_dir / "agy"
            fake_agy.write_text(
                f"#!{sys.executable}\n"
                "import time\n"
                "time.sleep(0.3)\n"
                "print('Gemini Models\\tWeekly Limit Remaining\\t70%\\t2026-11-30T20:00:00Z')\n"
                "print('Gemini Models\\tFive Hour Limit Remaining\\t70%\\t2026-11-26T00:00:00Z')\n",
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


if __name__ == "__main__":
    unittest.main()
