"""Test support: install the stub ``pi`` launcher and point PATH at it.

``StubPiCase`` is the shared base class: one temp directory per test, the stub
first on PATH for the duration of a ``run()`` block, and helpers to read back
what the stub observed.
"""

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

STUB_SCRIPT = Path(__file__).resolve().parent / "stub_pi.py"

#: arguments every call must carry, independent of flags
REQUIRED_FLAGS = ("--no-session", "--no-mcp", "--mode", "json", "--print")


def install_stub_pi(directory: Path, **env: str) -> dict:
    """Create ``pi.cmd`` / ``pi`` in ``directory``; return the STUB_PI_* environment."""
    python = Path(sys.executable)
    if os.name == "nt":
        launcher = directory / "pi.cmd"
        launcher.write_bytes(f'@echo off\r\n"{python}" "{STUB_SCRIPT}" %*\r\n'.encode("utf-8"))
    else:
        launcher = directory / "pi"
        launcher.write_text(f'#!/bin/sh\nexec "{python}" "{STUB_SCRIPT}" "$@"\n', encoding="utf-8")
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    env.setdefault("STUB_PI_ARGV_FILE", str(directory / "argv.json"))
    env.setdefault("STUB_PI_PID_FILE", str(directory / "pid.txt"))
    env.setdefault("STUB_PI_STDIN_FILE", str(directory / "stdin.txt"))
    return env


def stub_environment(directory: Path, env: dict) -> mock._patch_dict:
    """Context manager putting the stub first on PATH and setting STUB_PI_* variables."""
    return mock.patch.dict(os.environ, {"PATH": str(directory) + os.pathsep + os.environ.get("PATH", "")}, **env)


def stub_record(env: dict) -> dict:
    """The ``{argv, cwd, pid}`` record written by the stub launcher."""
    import json

    return json.loads(Path(env["STUB_PI_ARGV_FILE"]).read_text(encoding="utf-8"))


def stub_stdin(env: dict) -> str:
    """The prompt the stub received on stdin."""
    return Path(env["STUB_PI_STDIN_FILE"]).read_text(encoding="utf-8")


def user_message_text(events) -> str:
    """Text of the first user message in an event stream (what the model was asked)."""
    for event in events:
        if event.get("type") == "message_end" and event["message"].get("role") == "user":
            return event["message"]["content"]
    raise AssertionError("no user message in the event stream")


def pid_alive(pid: int) -> bool:
    """True while a process with this id exists (tasklist prints GBK text; decode defensively)."""
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, check=False).stdout
        return str(pid) in out.replace(b",", b"").decode("utf-8", errors="replace").split()
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class StubPiCase(unittest.TestCase):
    """Base class for tests that exercise code calling the Pi CLI through the stub."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="skill-creator-test-"))
        self.env = install_stub_pi(self.tmp)

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def stub_env(self, **extra: str) -> dict:
        return {**self.env, **extra}

    def path_with_stub(self) -> str:
        return str(self.tmp) + os.pathsep + os.environ.get("PATH", "")

    def run_stub(self, **stub: str):
        """Context manager: stub first on PATH with the given STUB_PI_* variables."""
        return stub_environment(self.tmp, self.stub_env(**stub))
