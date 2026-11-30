#!/usr/bin/env python3
"""Fake ``pi`` executable for the skill-creator test-suite.

Emits a canned JSON Lines event stream shaped like the real ``pi --mode json``
output. Behaviour is driven by environment variables so tests can exercise the
success, error, retry, noise, hang and non-zero-exit paths without a model.

    STUB_PI_MODE          echo (default) | sequence | error | retry-fail | empty
                          | noise | hang | exit | toolread
    STUB_PI_TEXT          assistant text (echo) or error message (error, retry-fail)
    STUB_PI_SEQUENCE_FILE JSON list of assistant texts; each call consumes the next one
    STUB_PI_COUNTER_FILE  file holding the sequence index (default: <sequence>.counter)
    STUB_PI_SLEEP         seconds to sleep before answering (hang)
    STUB_PI_EXIT          exit status (exit)
    STUB_PI_READ_PATH     value of args.path for the read tool call (toolread)
    STUB_PI_ARGV_FILE     when set, the received argv is written here as JSON
    STUB_PI_PID_FILE      when set, this process id is written here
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


def main() -> int:
    mode = os.environ.get("STUB_PI_MODE", "echo")
    if os.environ.get("STUB_PI_PID_FILE"):
        Path(os.environ["STUB_PI_PID_FILE"]).write_text(str(os.getpid()), encoding="utf-8")
    if os.environ.get("STUB_PI_ARGV_FILE"):
        Path(os.environ["STUB_PI_ARGV_FILE"]).write_text(
            json.dumps(sys.argv[1:], ensure_ascii=False), encoding="utf-8"
        )

    prompt = sys.stdin.buffer.read().decode("utf-8", errors="replace")

    if mode == "hang":
        time.sleep(float(os.environ.get("STUB_PI_SLEEP", "30")))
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
        index = int(counter.read_text()) if counter.exists() else 0
        counter.write_text(str(index + 1))
        text = json.loads(seq_file.read_text(encoding="utf-8"))[index]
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
