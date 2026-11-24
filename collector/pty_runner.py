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
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

try:
    import pwd
except ImportError:  # pragma: no cover
    pwd = None  # type: ignore[assignment]

from collector.vt_screen import render_vt_screen


_NVM_BIN_RE = re.compile(r"/v(\d+)\.(\d+)\.(\d+)/bin/?$")

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_PGIDS: Set[int] = set()
SHUTDOWN_EVENT = threading.Event()


def _register_pgid(pgid: int) -> None:
    with _ACTIVE_LOCK:
        _ACTIVE_PGIDS.add(pgid)


def _unregister_pgid(pgid: int) -> None:
    with _ACTIVE_LOCK:
        _ACTIVE_PGIDS.discard(pgid)


def _pgid_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _terminate_process_group(
    pgid: int,
    process: Optional[subprocess.Popen] = None,
    grace_sec: float = 0.45,
) -> None:
    """Terminate an entire process group (leader + descendants), escalating to SIGKILL."""
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        pass

    deadline = time.monotonic() + grace_sec
    while time.monotonic() < deadline:
        leader_done = True if process is None else (process.poll() is not None)
        if leader_done and not _pgid_alive(pgid):
            break
        time.sleep(0.04)

    if _pgid_alive(pgid) or (process is not None and process.poll() is None):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
        kill_wait_deadline = time.monotonic() + 0.5
        while time.monotonic() < kill_wait_deadline and _pgid_alive(pgid):
            time.sleep(0.02)

    if process is not None:
        try:
            process.wait(timeout=1.5)
        except Exception:
            pass


def terminate_all_active_pgids() -> None:
    """Kill all active child process groups registered by this collector process."""
    with _ACTIVE_LOCK:
        pgids = list(_ACTIVE_PGIDS)
    for pgid in pgids:
        _terminate_process_group(pgid, process=None, grace_sec=0.25)
        _unregister_pgid(pgid)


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

    # Raycast 等から起動されると USER/LOGNAME が欠落し macOS Keychain 参照が失敗することがあるため補完する
    if pwd is not None:
        try:
            pw = pwd.getpwuid(os.getuid())
            if not env.get("USER") and pw.pw_name:
                env["USER"] = pw.pw_name
            if not env.get("LOGNAME") and pw.pw_name:
                env["LOGNAME"] = pw.pw_name
            if not env.get("HOME") and pw.pw_dir:
                env["HOME"] = pw.pw_dir
        except Exception:
            pass

    bin_dir = str(Path(binary_path).resolve().parent)
    raw_bin_dir = str(Path(binary_path).parent)
    prefix_dirs: List[str] = []
    for d in (raw_bin_dir, bin_dir, "/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local" / "bin")):
        if d and d not in prefix_dirs:
            prefix_dirs.append(d)

    existing = [p for p in env.get("PATH", "").split(os.pathsep) if p and p not in prefix_dirs]
    env["PATH"] = os.pathsep.join(prefix_dirs + existing)
    return env


def run_short_command(
    cmd: List[str],
    env: Dict[str, str],
    timeout_sec: float = 5.0,
) -> Tuple[int, str, str]:
    """Run a short non-PTY command inside its own session with group cleanup."""
    if SHUTDOWN_EVENT.is_set():
        raise InterruptedError("Collector shutdown requested")

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=True,
    )
    pgid = proc.pid
    _register_pgid(pgid)
    try:
        stdout, stderr = proc.communicate(timeout=timeout_sec)
        return proc.returncode or 0, stdout or "", stderr or ""
    except subprocess.TimeoutExpired:
        _terminate_process_group(pgid, process=proc, grace_sec=0.2)
        raise
    finally:
        _terminate_process_group(pgid, process=proc, grace_sec=0.1)
        _unregister_pgid(pgid)


@dataclass
class PtyRunResult:
    screen: str
    raw_output: str
    timed_out: bool
    blocked: bool
    elapsed_ms: int
    complete: bool = False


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
    complete_pred: Optional[Callable[[str], bool]] = None,
    partial_pred: Optional[Callable[[str], bool]] = None,
    retry_slash_pred: Optional[Callable[[str], bool]] = None,
    retry_delay_sec: float = 2.5,
    post_slash_settle_sec: float = 1.5,
    partial_settle_sec: float = 2.5,
) -> PtyRunResult:
    """Launch a CLI inside a PTY, send a slash command safely, and guarantee group cleanup."""
    effective_complete_pred = complete_pred or done_pred

    if SHUTDOWN_EVENT.is_set():
        return PtyRunResult(
            screen="",
            raw_output="",
            timed_out=False,
            blocked=False,
            elapsed_ms=0,
            complete=False,
        )

    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    env = build_child_env(cmd[0])
    process: Optional[subprocess.Popen] = None
    pgid: Optional[int] = None
    try:
        process = subprocess.Popen(
            cmd,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
        pgid = process.pid
        _register_pgid(pgid)
    finally:
        try:
            os.close(slave)
        except OSError:
            pass

    assert process is not None and pgid is not None

    buf = bytearray()
    start = time.monotonic()
    stage = "BOOTING"
    stage_at = start
    retried = False
    timed_out = False
    blocked = False
    is_complete_result = False
    last_screen = ""
    last_change_at = start
    complete_since: Optional[float] = None
    partial_since: Optional[float] = None

    try:
        while True:
            if SHUTDOWN_EVENT.is_set():
                break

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
                is_complete = bool(effective_complete_pred and effective_complete_pred(last_screen))
                if is_complete:
                    if complete_since is None:
                        complete_since = now
                    partial_since = None
                    if (now - last_change_at >= 0.6 and now - complete_since >= 0.5) or (
                        now - complete_since >= post_slash_settle_sec
                    ):
                        is_complete_result = True
                        break
                else:
                    complete_since = None
                    is_partial = bool(partial_pred and partial_pred(last_screen))
                    if is_partial:
                        if partial_since is None:
                            partial_since = now
                        if now - last_change_at >= partial_settle_sec and now - partial_since >= partial_settle_sec:
                            break
                    else:
                        partial_since = None

                    if (
                        retry_slash_pred
                        and not retried
                        and now - stage_at >= retry_delay_sec
                        and retry_slash_pred(last_screen)
                    ):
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
        _terminate_process_group(pgid, process=process, grace_sec=0.45)
        _unregister_pgid(pgid)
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
        complete=is_complete_result,
    )
