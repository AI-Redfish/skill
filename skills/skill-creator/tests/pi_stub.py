"""Test support: install the stub ``pi`` launcher and point PATH at it."""

import os
import stat
import sys
import tempfile
from pathlib import Path
from unittest import mock

STUB_SCRIPT = Path(__file__).resolve().parent / "stub_pi.py"

#: arguments every call must carry, independent of flags
REQUIRED_FLAGS = ("--no-session", "--no-mcp", "--mode", "json", "--print")


def install_stub_pi(directory: Path | None = None, **env: str) -> tuple[Path, dict]:
    """Create ``pi.cmd`` / ``pi`` in ``directory`` (default: a fresh temp dir).

    Returns ``(directory, env)`` where ``env`` holds the STUB_PI_* variables
    plus the argv/pid capture files under that directory.
    """
    directory = Path(directory or tempfile.mkdtemp(prefix="stub-pi-"))
    python = Path(sys.executable)
    if os.name == "nt":
        launcher = directory / "pi.cmd"
        launcher.write_bytes(
            f'@echo off\r\n"{python}" "{STUB_SCRIPT}" %*\r\n'.encode("utf-8")
        )
    else:
        launcher = directory / "pi"
        launcher.write_text(f'#!/bin/sh\nexec "{python}" "{STUB_SCRIPT}" "$@"\n', encoding="utf-8")
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    env.setdefault("STUB_PI_ARGV_FILE", str(directory / "argv.json"))
    env.setdefault("STUB_PI_PID_FILE", str(directory / "pid.txt"))
    return directory, env


def stub_environment(directory: Path, env: dict) -> mock._patch_dict:
    """Context manager putting the stub first on PATH and setting STUB_PI_* variables."""
    return mock.patch.dict(os.environ, {"PATH": str(directory) + os.pathsep + os.environ.get("PATH", "")}, **env)


def argv_flags(env: dict) -> list[str]:
    import json

    return json.loads(Path(env["STUB_PI_ARGV_FILE"]).read_text(encoding="utf-8"))


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import subprocess

        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return f"{pid}" in out.replace(",", "")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
