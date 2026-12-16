"""
Push delivery into a live Codex session, through `codex queue`.

Responsibility: hand one rendered message to the Codex thread that owns this MCP server. An idle
thread starts a turn with it at once; a busy one takes it when its current turn ends (it does not
interrupt). The caller keeps the message in the spool when this reports a failure, so an older
Codex without `queue` behaves exactly as before.

Called by mcp.py, which learns the thread id from the `_meta` of each tools/call. Nothing earlier
carries it: verified against codex-cli 0.177.3, neither the environment nor `initialize` does.

Related: mcp.py (caller), spool.py (the fallback), installers.py `Codex` (the config entry).
"""
from __future__ import annotations

import os
import shutil
import subprocess
from typing import Optional

TIMEOUT_S = 10


def thread_id(params: dict) -> Optional[str]:
    """The Codex thread behind a tools/call, or None when the call is not from a user's thread."""
    meta = params.get("_meta")
    if not isinstance(meta, dict):
        return None
    turn = meta.get("x-codex-turn-metadata")
    # A subagent has a thread of its own; peers talk to the session the user sees, not to that.
    if isinstance(turn, dict) and turn.get("thread_source", "user") != "user":
        return None
    found = meta.get("threadId")
    return found if isinstance(found, str) and found else None


def host_binary() -> Optional[str]:
    """
    The codex that spawned us. Several versions can be installed side by side and PATH may name
    one too old for `queue`, so the parent process is asked before PATH is.
    """
    parent = os.getppid()
    try:
        path = os.readlink(f"/proc/{parent}/exe")  # Linux, where ps truncates the name
    except OSError:
        try:
            path = subprocess.run(
                ["ps", "-o", "comm=", "-p", str(parent)],
                capture_output=True, text=True, timeout=TIMEOUT_S,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            path = ""
    if os.path.basename(path) == "codex" and os.access(path, os.X_OK):
        return path
    return shutil.which("codex")


def queue(thread: str, body: str) -> Optional[str]:
    """Queue `body` on the thread. Returns None on success, else the reason it failed."""
    binary = host_binary()
    if binary is None:
        return "no codex binary found"
    try:
        done = subprocess.run(
            # stdin must not be inherited: ours is the MCP channel.
            [binary, "queue", f"--thread={thread}", f"--message={body}"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT_S,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return type(e).__name__  # str(e) would put the whole message in the log
    return None if done.returncode == 0 else (done.stderr.strip()[:300] or f"exit {done.returncode}")
