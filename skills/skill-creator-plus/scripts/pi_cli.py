#!/usr/bin/env python3
"""Shared helpers for driving the Pi CLI non-interactively.

Used by ``run_eval.py`` (trigger evaluation) and by ``improve_description.py`` /
``run_loop.py`` (description optimisation). All of them need the same plumbing:
locate the ``pi`` binary, run ``pi -p`` with the prompt on stdin, parse the JSON
Lines event stream, and kill the whole process tree on timeout. Claude CLI is
not used anywhere.

Design notes
------------
* The prompt always travels over stdin (UTF-8), never argv. Prompts embed whole
  SKILL.md bodies, which can exceed the Windows command-line limit, and on
  Windows argv goes through ``cmd.exe``, which would reinterpret ``%``, ``&``
  and friends. With stdin, Pi prepends it to the first prompt, so the first
  user message is exactly the prompt. Piping stdin also matters because the
  eval workers run without a usable inherited console.
* JSON mode reserves stdout for JSONL records and sends diagnostics to stderr.
  Only ``message_end`` events carry authoritative content; ``message_update``
  records are delta-only.
* A failed run is reported, not silently treated as "no result": an exhausted
  retry or a model error surfaces as :class:`PiModelError`, and a lost pipe is
  recorded in ``PiResult.read_errors`` and retried once.
* Pipes are drained by our own threads. ``Popen.communicate()`` returns
  ``None`` for a stream when its reader thread dies, which hides the cause;
  here the exception text is kept instead.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from scripts.utils import dated_out_dir

# Present in every non-interactive call: ephemeral session, no MCP servers.
BASE_FLAGS: tuple[str, ...] = ("--no-session", "--no-mcp", "--mode", "json", "--print")

# Turns the call into a pure text completion: no tools and no project or user
# resources (skills, AGENTS.md, extensions, templates, project trust).
ISOLATION_FLAGS: tuple[str, ...] = (
    "--no-tools",
    "--no-skills",
    "--no-context-files",
    "--no-extensions",
    "--no-prompt-templates",
    "--no-approve",
)

STDERR_TAIL_CHARS = 2000
READ_CHUNK_BYTES = 1 << 16
DRAIN_SECONDS = 10
KILL_WAIT_SECONDS = 10


class PiCliError(RuntimeError):
    """Pi could not be started."""


class PiModelError(RuntimeError):
    """Pi ran, but the event stream shows that the model turn did not succeed."""


@dataclass
class PiResult:
    """Outcome of one ``pi -p`` invocation (possibly after a retry)."""

    events: list[dict] = field(default_factory=list)
    stderr: str = ""
    returncode: int | None = None
    timed_out: bool = False
    elapsed: float = 0.0
    command: list[str] = field(default_factory=list)
    #: True when stdout could not be read to EOF (reader error or stuck pipe).
    output_lost: bool = False
    read_errors: list[str] = field(default_factory=list)
    #: One record per attempt, oldest first, for diagnostics.
    attempts: list[dict] = field(default_factory=list)

    def error_summary(self) -> str | None:
        """Human-readable failure markers, or ``None`` when none were found."""
        details = error_details(self.events)
        if self.timed_out:
            details.insert(0, "timed out")
        if self.output_lost:
            details.append("stdout pipe lost")
        details.extend(self.read_errors)
        if self.stderr.strip():
            details.append(f"stderr: {self.stderr.strip()[-400:]}")
        if len(self.attempts) > 1:
            details.append(f"attempts: {self.attempts}")
        return "; ".join(details) if details else None


def find_pi() -> str:
    """Return the Pi launcher found on PATH."""
    for name in ("pi", "pi.cmd", "pi.exe"):
        found = shutil.which(name)
        if found:
            return found
    raise PiCliError(
        "Pi CLI not found on PATH; trigger evaluation and description "
        "improvement need the Pi runtime (npm package @earendil-works/pi-coding-agent)"
    )


def build_command(*, model: str | None = None, flags: Sequence[str] = (), message: str | None = None) -> list[str]:
    """Assemble the argv. ``message`` is optional because prompts normally go over stdin."""
    cmd = [find_pi(), *BASE_FLAGS, *flags]
    if model:
        cmd.extend(("--model", model))
    if message is not None:
        cmd.extend(("--", message))
    return cmd


def iter_events(output: str) -> Iterator[dict]:
    """Yield event objects from a JSONL stream, skipping blank and non-JSON lines."""
    for raw in output.split("\n"):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("\ufeff"):
            line = line[1:]
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            yield event


def assistant_messages(events: Sequence[dict]) -> list[dict]:
    """Completed assistant messages, in order."""
    return [
        event["message"]
        for event in events
        if event.get("type") == "message_end"
        and isinstance(event.get("message"), dict)
        and event["message"].get("role") == "assistant"
    ]


def message_text(message: dict) -> str:
    """Concatenate the text blocks of a message (content may be a string or a block list)."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return ""


def error_details(events: Sequence[dict]) -> list[str]:
    """Collect failure markers from the stream; empty when the run succeeded."""
    details: list[str] = []
    for event in events:
        kind = event.get("type")
        if kind == "auto_retry_end" and event.get("success") is False:
            details.append(f"automatic retries exhausted: {event.get('finalError')}")
        elif kind == "message_end":
            message = event.get("message")
            if isinstance(message, dict) and message.get("role") == "assistant" and message.get("stopReason") in ("error", "aborted"):
                details.append(f"assistant turn {message.get('stopReason')}: {message.get('errorMessage') or 'no error message'}")
        elif kind == "message_update":
            inner = event.get("assistantMessageEvent")
            if isinstance(inner, dict) and inner.get("type") == "error":
                details.append(f"provider stream error: {inner.get('error')}")
    return details


def final_assistant_text(events: Sequence[dict]) -> str:
    """Return the text of the last completed assistant message.

    Raises :class:`PiModelError` when the stream shows no assistant message or a
    failed turn, so callers never mistake a broken run for an empty answer.
    """
    messages = assistant_messages(events)
    if not messages:
        suffix = error_details(events)
        raise PiModelError("Pi produced no assistant message" + (f" ({'; '.join(suffix)})" if suffix else ""))
    last = messages[-1]
    stop = last.get("stopReason")
    if stop in ("error", "aborted"):
        raise PiModelError(f"Pi assistant turn ended with stopReason={stop}: {last.get('errorMessage') or 'no error message'}")
    text = message_text(last).strip()
    if not text:
        raise PiModelError("Pi assistant message contained no text content")
    return text


def _pump(stream, sink: list[bytes], errors: list[str], name: str) -> None:
    """Read one pipe to EOF in chunks. A read error is recorded, never swallowed."""
    try:
        while True:
            chunk = stream.read1(READ_CHUNK_BYTES)
            if not chunk:
                break
            sink.append(chunk)
    except Exception as exc:  # noqa: BLE001 - the text is the diagnostic
        errors.append(f"{name}: {type(exc).__name__}: {exc}")
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _feed_stdin(stream, data: bytes) -> None:
    try:
        stream.write(data)
        stream.close()
    except (BrokenPipeError, OSError):
        pass  # the child exited without reading the prompt


def _kill_process_tree(process: subprocess.Popen) -> None:
    """Kill the launcher and everything it spawned (the .cmd shim spawns node)."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True, check=False,
        )
    try:
        process.kill()
    except OSError:
        pass
    try:
        process.wait(timeout=KILL_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        pass


def _run_once(argv, cwd, child_env, prompt_bytes: bytes, timeout: float) -> dict:
    process = subprocess.Popen(
        argv,
        cwd=str(cwd),
        env=child_env,
        shell=os.name == "nt",
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []
    read_errors: list[str] = []
    readers: dict[str, threading.Thread] = {}
    for name, stream, sink in (("stdout", process.stdout, stdout_chunks), ("stderr", process.stderr, stderr_chunks)):
        thread = threading.Thread(target=_pump, args=(stream, sink, read_errors, name), daemon=True)
        thread.start()
        readers[name] = thread
    threading.Thread(target=_feed_stdin, args=(process.stdin, prompt_bytes), daemon=True).start()

    timed_out = False
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_process_tree(process)

    # The process is gone; give the pipes a bounded time to reach EOF. A
    # grandchild that still holds the pipe leaves its reader thread alive.
    deadline = time.monotonic() + DRAIN_SECONDS
    for thread in readers.values():
        thread.join(max(0.0, deadline - time.monotonic()))
    stdout_lost = readers["stdout"].is_alive() or any(item.startswith("stdout:") for item in read_errors)
    return {
        "stdout": b"".join(stdout_chunks),
        "stderr": b"".join(stderr_chunks),
        "returncode": process.returncode,
        "timed_out": timed_out,
        "read_errors": read_errors,
        "output_lost": stdout_lost,
    }


def run_pi(
    *,
    prompt: str,
    cwd: os.PathLike[str] | str,
    model: str | None = None,
    flags: Sequence[str] = (),
    timeout: float = 300,
    attempts: int = 2,
    path_prefix: os.PathLike[str] | str | None = None,
) -> PiResult:
    """Run ``pi -p`` once with ``prompt`` on stdin and return the parsed event stream.

    ``cwd`` should be a disposable directory: it controls which project-local
    resources Pi discovers. A timeout kills the process tree and sets
    ``timed_out``. When stdout could not be read, or Pi died before emitting
    anything, the call is retried up to ``attempts`` times in total.
    ``path_prefix`` is put first on the child's PATH (a directory of stand-in
    commands the agent is not allowed to run).
    """
    cmd = build_command(model=model, flags=flags)
    child_env = os.environ.copy()
    child_env.pop("CLAUDECODE", None)
    child_env["PYTHONUTF8"] = "1"
    if path_prefix is not None:
        child_env["PATH"] = str(path_prefix) + os.pathsep + child_env.get("PATH", "")
    argv = subprocess.list2cmdline(cmd) if os.name == "nt" else cmd
    prompt_bytes = prompt.encode("utf-8")
    result = PiResult(command=cmd)
    started = time.monotonic()
    attempts = max(1, attempts)
    last: dict = {}
    for attempt in range(1, attempts + 1):
        try:
            last = _run_once(argv, cwd, child_env, prompt_bytes, timeout)
        except OSError as exc:
            result.elapsed = time.monotonic() - started
            raise PiCliError(f"could not start the Pi CLI ({cmd[0]}): {exc}") from exc
        result.attempts.append({
            "attempt": attempt,
            "returncode": last["returncode"],
            "timed_out": last["timed_out"],
            "output_lost": last["output_lost"],
            "read_errors": list(last["read_errors"]),
        })
        transient = last["output_lost"] or (last["returncode"] not in (0, None) and not last["stdout"])
        if transient and not last["timed_out"] and attempt < attempts:
            continue
        break
    result.elapsed = time.monotonic() - started
    result.returncode = last["returncode"]
    result.timed_out = last["timed_out"]
    result.output_lost = last["output_lost"]
    result.read_errors = list(last["read_errors"])
    result.stderr = last["stderr"].decode("utf-8", errors="replace")[-STDERR_TAIL_CHARS:]
    result.events = list(iter_events(last["stdout"].decode("utf-8", errors="replace")))
    return result


def run_pi_text(*, prompt: str, model: str | None = None, flags: Sequence[str] = (), timeout: float = 600,
                workdir: Path | None = None) -> tuple[str, dict]:
    """Run a pure text completion in an isolated temporary project.

    The throwaway project lives under ``<workdir>/.agents/out/YYYYMMDD/skill-creator-plus/tmp/``
    (rule 11; ``workdir`` defaults to the current directory) and is removed afterwards, never in the system TEMP.

    Returns ``(text, info)`` where ``info`` holds ``elapsed_seconds`` and, when
    Pi reported them, ``response_model``, ``stop_reason`` and ``usage`` for
    logging. Raises ``RuntimeError`` on any failure so callers cannot continue
    with a missing answer.
    """
    base = Path(workdir).expanduser() if workdir else Path.cwd()
    workdir = tempfile.mkdtemp(prefix="skill-creator-pi-", dir=dated_out_dir(base, "skill-creator-plus", "tmp"))
    result: PiResult | None = None
    try:
        result = run_pi(prompt=prompt, cwd=workdir, model=model, flags=(*flags, *ISOLATION_FLAGS), timeout=timeout)
        if result.timed_out or result.output_lost:
            raise PiModelError(f"Pi run did not complete ({result.error_summary() or 'unknown reason'})")
        text = final_assistant_text(result.events)
    except (PiCliError, PiModelError) as exc:
        summary = result.error_summary() if result is not None else None
        raise RuntimeError(str(exc) + (f" [{summary}]" if summary and summary not in str(exc) else "")) from exc
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    info: dict = {"elapsed_seconds": round(result.elapsed, 1)}
    last = assistant_messages(result.events)[-1]
    for key in ("responseModel", "stopReason", "usage"):
        if last.get(key) is not None:
            info[key] = last[key]
    return text, info
