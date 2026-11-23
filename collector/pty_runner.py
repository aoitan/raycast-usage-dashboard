"""Safe PTY runner and CLI binary resolution for Raycast/macOS environments."""

import fcntl
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import termios
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from collector.vt_screen import render_vt_screen


_NVM_BIN_RE = re.compile(r"/v(\d+)\.(\d+)\.(\d+)/bin/?$")


def _semver_key(path_str: str) -> Tuple[int, int, int]:
    m = _NVM_BIN_RE.search(path_str)
    if not m:
        return (-1, -1, -1)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _default_search_dirs() -> List[str]:
    home = Path.home()
    dirs = [
        "/opt/homebrew/bin",
        "/usr/local/bin",
        str(home / ".local" / "bin"),
        str(home / ".antigravity" / "antigravity" / "bin"),
        str(home / ".gemini" / "antigravity" / "bin"),
    ]
    nvm_bins = [str(p) for p in (home / ".nvm" / "versions" / "node").glob("v*/bin") if p.is_dir()]
    nvm_bins.sort(key=_semver_key, reverse=True)
    dirs.extend(nvm_bins)

    env_path = os.environ.get("PATH", "")
    for segment in env_path.split(os.pathsep):
        if segment and segment not in dirs:
            dirs.append(segment)
    return dirs


def resolve_binary(
    name: str,
    override: Optional[str] = None,
    extra_search_dirs: Optional[List[str]] = None,
) -> Optional[str]:
    """Resolve an executable binary path cleanly even under Raycast's minimal PATH."""
    if override:
        expanded = os.path.expanduser(override)
        if os.path.isfile(expanded) and os.access(expanded, os.X_OK):
            return expanded
        return None

    if extra_search_dirs is not None:
        nvm_dirs = [d for d in extra_search_dirs if _NVM_BIN_RE.search(d)]
        other_dirs = [d for d in extra_search_dirs if not _NVM_BIN_RE.search(d)]
        nvm_dirs.sort(key=_semver_key, reverse=True)
        search_dirs = other_dirs + nvm_dirs
    else:
        search_dirs = _default_search_dirs()

    for directory in search_dirs:
        candidate = os.path.join(os.path.expanduser(directory), name)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate

    if extra_search_dirs is None:
        return shutil.which(name)
    return None


def build_child_env(binary_path: str) -> Dict[str, str]:
    """Build a subprocess environment ensuring the binary's sibling node/tools are on PATH."""
    env = os.environ.copy()
    env["TERM"] = "xterm-256color"
    env.setdefault("LANG", "en_US.UTF-8")
    env.setdefault("LC_ALL", "en_US.UTF-8")

    bin_dir = str(Path(binary_path).resolve().parent)
    raw_bin_dir = str(Path(binary_path).parent)
    prefix_dirs: List[str] = []
    for d in (raw_bin_dir, bin_dir, "/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local" / "bin")):
        if d and d not in prefix_dirs:
            prefix_dirs.append(d)

    existing = [p for p in env.get("PATH", "").split(os.pathsep) if p and p not in prefix_dirs]
    env["PATH"] = os.pathsep.join(prefix_dirs + existing)
    return env


@dataclass
class PtyRunResult:
    screen: str
    raw_output: str
    timed_out: bool
    blocked: bool
    elapsed_ms: int


def run_pty_command(
    cmd: List[str],
    slash_cmd: str,
    cwd: Optional[str] = None,
    timeout_sec: float = 15.0,
    rows: int = 60,
    cols: int = 120,
    min_boot_wait_sec: float = 1.5,
    ready_pred: Optional[Callable[[str], bool]] = None,
    blocking_pred: Optional[Callable[[str], bool]] = None,
    done_pred: Optional[Callable[[str], bool]] = None,
    retry_slash_pred: Optional[Callable[[str], bool]] = None,
    retry_delay_sec: float = 2.5,
    post_slash_settle_sec: float = 1.5,
) -> PtyRunResult:
    """Launch a CLI inside a PTY, send a slash command safely, and guarantee process cleanup."""
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    env = build_child_env(cmd[0])
    process = subprocess.Popen(
        cmd,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        cwd=cwd,
        env=env,
        preexec_fn=os.setsid,
    )
    os.close(slave)

    buf = bytearray()
    start = time.monotonic()
    stage = "BOOTING"
    stage_at = start
    retried = False
    timed_out = False
    blocked = False
    last_screen = ""
    last_change_at = start

    try:
        while True:
            now = time.monotonic()
            if now - start >= timeout_sec:
                timed_out = True
                break

            readable, _, _ = select.select([master], [], [], 0.12)
            if readable:
                try:
                    chunk = os.read(master, 65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if b"\x1b[6n" in chunk:
                        os.write(master, b"\x1b[1;1R")
                    if b"\x1b[c" in chunk or b"\x1b[0c" in chunk:
                        os.write(master, b"\x1b[?62;c")
                except OSError:
                    break

                decoded = buf.decode("utf-8", errors="replace")
                screen = render_vt_screen(decoded, rows=rows, cols=cols)
                if screen != last_screen:
                    last_screen = screen
                    last_change_at = time.monotonic()

            now = time.monotonic()
            if blocking_pred and last_screen and blocking_pred(last_screen):
                blocked = True
                break

            if stage == "BOOTING":
                is_ready = ready_pred(last_screen) if ready_pred else bool(last_screen)
                if (now - start >= min_boot_wait_sec and is_ready) or (now - start >= min(timeout_sec * 0.55, 6.5)):
                    os.write(master, slash_cmd.encode("utf-8"))
                    stage = "SLASH_TYPED"
                    stage_at = now
            elif stage == "SLASH_TYPED":
                if now - stage_at >= 0.45:
                    os.write(master, b"\r")
                    stage = "WAITING_RESULT"
                    stage_at = now
            elif stage == "WAITING_RESULT":
                if done_pred and done_pred(last_screen):
                    if now - last_change_at >= 0.6 or now - stage_at >= post_slash_settle_sec:
                        break
                elif retry_slash_pred and not retried and now - stage_at >= retry_delay_sec and retry_slash_pred(last_screen):
                    os.write(master, slash_cmd.encode("utf-8"))
                    retried = True
                    stage = "RETRY_TYPED"
                    stage_at = now
            elif stage == "RETRY_TYPED":
                if now - stage_at >= 0.45:
                    os.write(master, b"\r")
                    stage = "WAITING_RESULT"
                    stage_at = now

            if process.poll() is not None and not select.select([master], [], [], 0.05)[0]:
                break
    finally:
        try:
            pgid = os.getpgid(process.pid)
            os.killpg(pgid, signal.SIGTERM)
            deadline = time.monotonic() + 0.35
            while time.monotonic() < deadline and process.poll() is None:
                time.sleep(0.05)
            if process.poll() is None:
                os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
        try:
            process.wait(timeout=2.0)
        except Exception:
            pass
        try:
            os.close(master)
        except OSError:
            pass

    raw_output = buf.decode("utf-8", errors="replace")
    final_screen = render_vt_screen(raw_output, rows=rows, cols=cols)
    elapsed_ms = int((time.monotonic() - start) * 1000)
    return PtyRunResult(
        screen=final_screen,
        raw_output=raw_output,
        timed_out=timed_out,
        blocked=blocked,
        elapsed_ms=elapsed_ms,
    )
