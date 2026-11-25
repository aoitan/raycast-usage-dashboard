"""Safe non-PTY subprocess / JSON-RPC runner and CLI binary resolution."""

import json
import os
import re
import select
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

try:
    import pwd
except ImportError:  # pragma: no cover
    pwd = None  # type: ignore[assignment]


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
    """Build a subprocess environment ensuring PATH, locale, NO_COLOR, and USER/LOGNAME/HOME."""
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    env.setdefault("TERM", "xterm-256color")
    env.setdefault("LANG", "en_US.UTF-8")
    env.setdefault("LC_ALL", "en_US.UTF-8")

    # Raycast 等から起動されると USER/LOGNAME が欠落し macOS Keychain 参照が失敗するため補完する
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


@dataclass
class CommandResult:
    returncode: Optional[int]
    stdout: str
    stderr: str
    timed_out: bool
    elapsed_ms: int


def run_cli_command(
    cmd: List[str],
    env: Dict[str, str],
    timeout_sec: float = 15.0,
    cwd: Optional[str] = None,
) -> CommandResult:
    """Run a non-interactive CLI command with stdin=DEVNULL and guaranteed group cleanup."""
    if SHUTDOWN_EVENT.is_set():
        raise InterruptedError("Collector shutdown requested")

    started = time.monotonic()
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=env,
        bufsize=0,
        start_new_session=True,
    )
    pgid = proc.pid
    _register_pgid(pgid)
    timed_out = False
    stdout_buf = bytearray()
    stderr_buf = bytearray()

    try:
        stdout_fd = proc.stdout.fileno() if proc.stdout is not None else -1
        stderr_fd = proc.stderr.fileno() if proc.stderr is not None else -1
        watch_fds: List[int] = [fd for fd in (stdout_fd, stderr_fd) if fd >= 0]
        deadline = started + timeout_sec
        leader_exited_at: Optional[float] = None

        while watch_fds:
            if SHUTDOWN_EVENT.is_set():
                break
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                timed_out = True
                break

            if proc.poll() is not None:
                if leader_exited_at is None:
                    leader_exited_at = now
                elif now - leader_exited_at >= 0.2:
                    break

            wait_slice = 0.05 if leader_exited_at is not None else min(0.15, remaining)
            readable, _, _ = select.select(watch_fds, [], [], wait_slice)
            if not readable:
                if leader_exited_at is not None and (time.monotonic() - leader_exited_at >= 0.12):
                    break
                continue

            for fd in readable:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    chunk = b""
                if not chunk:
                    if fd in watch_fds:
                        watch_fds.remove(fd)
                    continue
                if fd == stdout_fd:
                    stdout_buf.extend(chunk)
                elif fd == stderr_fd:
                    stderr_buf.extend(chunk)

        if not timed_out and not SHUTDOWN_EVENT.is_set() and proc.poll() is None:
            wait_left = max(0.0, deadline - time.monotonic())
            try:
                proc.wait(timeout=wait_left)
            except subprocess.TimeoutExpired:
                timed_out = True
    finally:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        _terminate_process_group(pgid, process=proc, grace_sec=0.35)
        _unregister_pgid(pgid)

    elapsed_ms = int((time.monotonic() - started) * 1000)
    return CommandResult(
        returncode=proc.returncode,
        stdout=bytes(stdout_buf).decode("utf-8", errors="replace"),
        stderr=bytes(stderr_buf).decode("utf-8", errors="replace"),
        timed_out=timed_out,
        elapsed_ms=elapsed_ms,
    )


@dataclass
class JsonRpcResult:
    responses: Dict[Any, Dict[str, Any]]
    stderr: str
    timed_out: bool
    returncode: Optional[int]
    elapsed_ms: int


def run_jsonrpc_session(
    cmd: List[str],
    messages: List[Dict[str, Any]],
    expect_ids: Set[Any],
    env: Dict[str, str],
    timeout_sec: float = 15.0,
    cwd: Optional[str] = None,
) -> JsonRpcResult:
    """Run a newline-delimited JSON-RPC stdio session with non-blocking stderr drain and group cleanup."""
    if SHUTDOWN_EVENT.is_set():
        raise InterruptedError("Collector shutdown requested")

    started = time.monotonic()
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=env,
        bufsize=0,
        start_new_session=True,
    )
    pgid = proc.pid
    _register_pgid(pgid)

    responses: Dict[Any, Dict[str, Any]] = {}
    stderr_chunks = bytearray()
    max_stderr_bytes = 256 * 1024
    stdout_buf = bytearray()
    timed_out = False

    try:
        if proc.stdin is not None:
            payload_bytes = "".join(json.dumps(msg, separators=(",", ":")) + "\n" for msg in messages).encode("utf-8")
            proc.stdin.write(payload_bytes)
            proc.stdin.flush()

        watch_fds: List[int] = []
        stdout_fd = proc.stdout.fileno() if proc.stdout is not None else -1
        stderr_fd = proc.stderr.fileno() if proc.stderr is not None else -1
        if stdout_fd >= 0:
            watch_fds.append(stdout_fd)
        if stderr_fd >= 0:
            watch_fds.append(stderr_fd)

        deadline = started + timeout_sec
        while watch_fds:
            if SHUTDOWN_EVENT.is_set():
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break

            readable, _, _ = select.select(watch_fds, [], [], min(0.15, remaining))
            if not readable:
                if proc.poll() is not None and not watch_fds:
                    break
                continue

            for fd in readable:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    chunk = b""

                if not chunk:
                    if fd in watch_fds:
                        watch_fds.remove(fd)
                    continue

                if fd == stderr_fd:
                    if len(stderr_chunks) < max_stderr_bytes:
                        stderr_chunks.extend(chunk[: max_stderr_bytes - len(stderr_chunks)])
                elif fd == stdout_fd:
                    stdout_buf.extend(chunk)
                    while b"\n" in stdout_buf:
                        raw_line, _, rest = stdout_buf.partition(b"\n")
                        stdout_buf = bytearray(rest)
                        line_str = raw_line.decode("utf-8", errors="replace").strip()
                        if not line_str:
                            continue
                        try:
                            obj = json.loads(line_str)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(obj, dict) and "id" in obj:
                            responses[obj["id"]] = obj

            if expect_ids and expect_ids.issubset(responses.keys()):
                break

        # Trailing partial stdout line on EOF
        if stdout_buf:
            line_str = stdout_buf.decode("utf-8", errors="replace").strip()
            if line_str:
                try:
                    obj = json.loads(line_str)
                    if isinstance(obj, dict) and "id" in obj:
                        responses[obj["id"]] = obj
                except json.JSONDecodeError:
                    pass
    finally:
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        _terminate_process_group(pgid, process=proc, grace_sec=0.35)
        _unregister_pgid(pgid)

    elapsed_ms = int((time.monotonic() - started) * 1000)
    return JsonRpcResult(
        responses=responses,
        stderr=bytes(stderr_chunks).decode("utf-8", errors="replace"),
        timed_out=timed_out,
        returncode=proc.returncode,
        elapsed_ms=elapsed_ms,
    )
