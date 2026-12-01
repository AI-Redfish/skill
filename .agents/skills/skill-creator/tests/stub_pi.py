#!/usr/bin/env python3
"""Fake ``pi`` executable for the skill-creator test-suite.

Emits a canned JSON Lines event stream shaped like the real ``pi --mode json``
output. Behaviour is driven by environment variables so tests can exercise the
success, error, retry, noise, hang and non-zero-exit paths without a model.

    STUB_PI_MODE          echo (default) | sequence | error | retry-fail | empty
                          | noise | stall | hang | crash | exit | toolread
                          Use "|" to chain modes for successive calls ("crash|echo").
    STUB_PI_TEXT          assistant text (echo) or error message (error, retry-fail)
    STUB_PI_SEQUENCE_FILE JSON list of assistant texts; each call consumes the next one
    STUB_PI_COUNTER_FILE  file holding the sequence index (default: <sequence>.counter)
    STUB_PI_MODE_COUNTER  file holding the mode index for chained modes (default: <argv>.mode)
    STUB_PI_SLEEP         seconds to sleep: ``stall`` sleeps before emitting anything;
                          ``hang`` first emits a bash tool call, then sleeps (the agent worked)
    STUB_PI_EXIT          exit status (crash, exit)
    STUB_PI_READ_PATH     value of args.path for the read tool call (toolread)
    STUB_PI_ARGV_FILE     when set, {argv, cwd, pid} of this call is written here as JSON
    STUB_PI_PID_FILE      when set, this process id is written here
    STUB_PI_STDIN_FILE    when set, the prompt received on stdin is written here
    STUB_PI_CAPTURE_PATH  path (relative to cwd) of a file whose content is copied to
                          STUB_PI_CAPTURE_FILE, e.g. the staged SKILL.md of an eval project

``crash`` exits with a non-zero status after writing only to stderr (a launcher
that died before emitting an event); ``exit`` additionally prints a non-JSON
line to stdout.
"""

import json
import os
import sys
import time
from pathlib import Path


def _line(**event) -> str:
    return json.dumps(event, ensure_ascii=False)


def _emit(text: str) -> None:
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def _assistant(content, stop_reason="stop", error_message=None):
    message = {
        "role": "assistant",
        "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": content}]
        if isinstance(content, str) else content,
        "stopReason": stop_reason,
        "timestamp": 0,
    }
    if error_message is not None:
        message["errorMessage"] = error_message
    _emit(_line(type="message_start", message={**message, "content": []}))
    _emit(_line(type="message_end", message=message))
    return message


def _next_index(path: Path) -> int:
    """Return the current counter value and increment it (one call = one tick)."""
    index = int(path.read_text(encoding="utf-8")) if path.exists() else 0
    path.write_text(str(index + 1), encoding="utf-8")
    return index


def main() -> int:
    argv_file = os.environ.get("STUB_PI_ARGV_FILE")
    if os.environ.get("STUB_PI_PID_FILE"):
        Path(os.environ["STUB_PI_PID_FILE"]).write_text(str(os.getpid()), encoding="utf-8")
    if os.environ.get("STUB_PI_ARGV_FILE"):
        Path(os.environ["STUB_PI_ARGV_FILE"]).write_text(
            json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "pid": os.getpid(),
                        "path_head": os.environ.get("PATH", "")[:600]}, ensure_ascii=False),
            encoding="utf-8",
        )

    prompt = sys.stdin.buffer.read().decode("utf-8", errors="replace")
    if os.environ.get("STUB_PI_STDIN_FILE"):
        Path(os.environ["STUB_PI_STDIN_FILE"]).write_text(prompt, encoding="utf-8")
    capture_file = os.environ.get("STUB_PI_CAPTURE_FILE")
    if capture_file and os.environ.get("STUB_PI_CAPTURE_PATH"):
        try:
            captured = Path(os.environ["STUB_PI_CAPTURE_PATH"]).read_text(encoding="utf-8")
        except OSError as exc:
            captured = f"<unreadable: {exc}>"
        Path(capture_file).write_text(captured, encoding="utf-8")

    modes = os.environ.get("STUB_PI_MODE", "echo").split("|")
    if len(modes) > 1:
        mode_file = Path(os.environ.get("STUB_PI_MODE_COUNTER", (argv_file or "stub-pi") + ".mode"))
        mode = modes[min(_next_index(mode_file), len(modes) - 1)]
    else:
        mode = modes[0]

    if mode == "stall":
        time.sleep(float(os.environ.get("STUB_PI_SLEEP", "30")))
    if mode in ("crash", "exit"):
        if mode == "exit":
            _emit("this line is not json")
        sys.stderr.write(os.environ.get("STUB_PI_TEXT", "stub failure") + "\n")
        return int(os.environ.get("STUB_PI_EXIT", "7"))

    _emit(_line(type="session", version=3, id="stub", timestamp="1970-01-01T00:00:00.000Z", cwd=os.getcwd()))
    _emit(_line(type="agent_start"))
    _emit(_line(type="turn_start"))
    _emit(_line(type="message_start", message={"role": "user", "content": prompt, "timestamp": 0}))
    _emit(_line(type="message_end", message={"role": "user", "content": prompt, "timestamp": 0}))
    if mode == "noise":
        sys.stdout.write("\nnot json at all\n\r\n\xef\xbb\xbf" + _line(type="queue_update", steering=[], followUp=[]) + "\n\n")
        sys.stdout.flush()
    if mode == "toolread":
        read_path = os.environ.get("STUB_PI_READ_PATH", "")
        _emit(_line(type="tool_execution_start", toolCallId="call_1", toolName="read", args={"path": read_path}))
        _emit(_line(type="tool_execution_end", toolCallId="call_1", toolName="read",
                    result={"content": [{"type": "text", "text": "file"}], "details": {}}, isError=False, durationMs=1))
    if mode == "hang":
        # the agent starts working (a bash call on something other than the skill), then never finishes
        _emit(_line(type="message_end", message={"role": "assistant", "stopReason": "toolUse", "timestamp": 0,
                "content": [{"type": "toolcall", "id": "call_9", "toolName": "bash", "arguments": {"command": "ls"}}]}))
        _emit(_line(type="tool_execution_start", toolCallId="call_9", toolName="bash", args={"command": "ls"}))
        time.sleep(float(os.environ.get("STUB_PI_SLEEP", "30")))
    if mode == "retry-fail":
        _emit(_line(type="auto_retry_start", attempt=1, maxAttempts=3, delayMs=0,
                    errorMessage=os.environ.get("STUB_PI_TEXT", "403 INSUFFICIENT_BALANCE")))
        _emit(_line(type="auto_retry_end", success=False, attempt=3,
                    finalError=os.environ.get("STUB_PI_TEXT", "403 INSUFFICIENT_BALANCE")))
        _emit(_line(type="message_update", usage={}, assistantMessageEvent={
            "type": "error", "reason": "error", "error": os.environ.get("STUB_PI_TEXT", "403")}))
    if mode == "empty":
        text, stop = "", "stop"
    elif mode in ("error", "retry-fail"):
        text, stop = "", "error"
    elif mode == "sequence":
        seq_file = Path(os.environ["STUB_PI_SEQUENCE_FILE"])
        counter = Path(os.environ.get("STUB_PI_COUNTER_FILE", str(seq_file) + ".counter"))
        texts = json.loads(seq_file.read_text(encoding="utf-8"))
        text = texts[min(_next_index(counter), len(texts) - 1)]
        stop = "stop"
    else:
        text, stop = os.environ.get("STUB_PI_TEXT", "pong"), "stop"

    if mode in ("error", "retry-fail"):
        _assistant(text, stop, os.environ.get("STUB_PI_TEXT", "model error"))
    elif mode == "empty":
        pass
    else:
        _assistant(text, stop)
    last = _line(type="turn_end", message={}, toolResults=[])
    _emit(last)
    _emit(_line(type="agent_end", messages=[], willRetry=False))
    _emit(_line(type="agent_settled", aborted=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
