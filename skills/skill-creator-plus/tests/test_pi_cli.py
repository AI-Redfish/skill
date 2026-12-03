"""pi_cli: event-stream parsing, final-text extraction, and the process plumbing.

The process tests run against the stub launcher (tests/stub_pi.py), so no model
or network is involved. The single real-model test is skipped unless
PI_INTEGRATION=1 is set.
"""

import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from scripts import pi_cli
from tests.pi_stub import REQUIRED_FLAGS, StubPiCase, pid_alive, stub_record, user_message_text

# Longer than the Windows command line limit and full of characters cmd.exe
# would reinterpret if the prompt ever went through argv.
LONG_PROMPT = ("x" * 70000) + " %PATH% & | ^ < > \" ' ` 中文\n\tend"


def message_end(role, content, stop_reason=None, error_message=None):
    message = {"role": role, "content": content, "timestamp": 0}
    if stop_reason is not None:
        message["stopReason"] = stop_reason
    if error_message is not None:
        message["errorMessage"] = error_message
    return {"type": "message_end", "message": message}


def text_block(text):
    return [{"type": "thinking", "thinking": ""}, {"type": "text", "text": text}]


class IterEventsTests(unittest.TestCase):
    def test_skips_blank_noise_bom_and_carriage_returns(self):
        raw = '\n{"type":"a"}\r\n\r\nnot json\n\ufeff{"type":"b"}\n[1, 2]\n{"type":"c"}'
        self.assertEqual([event["type"] for event in pi_cli.iter_events(raw)], ["a", "b", "c"])

    def test_unicode_separators_inside_strings_do_not_split_records(self):
        payload = "first\u2028second\u2029third"
        raw = json.dumps({"type": "text", "text": payload}, ensure_ascii=False)
        self.assertEqual(list(pi_cli.iter_events(raw)), [{"type": "text", "text": payload}])


class FinalAssistantTextTests(unittest.TestCase):
    def test_returns_last_assistant_text_and_ignores_thinking(self):
        events = [
            message_end("system", ""),
            message_end("user", "q"),
            message_end("assistant", text_block("first"), "toolUse"),
            {"type": "tool_execution_start", "toolName": "read", "args": {}},
            message_end("assistant", [{"type": "text", "text": " final "}, {"type": "text", "text": "answer"}], "stop"),
        ]
        self.assertEqual(pi_cli.final_assistant_text(events), "final answer")

    def test_accepts_plain_string_content(self):
        self.assertEqual(pi_cli.final_assistant_text([message_end("assistant", "plain", "stop")]), "plain")

    def test_empty_stream_raises_without_details(self):
        with self.assertRaises(pi_cli.PiModelError) as context:
            pi_cli.final_assistant_text([{"type": "agent_start"}])
        self.assertEqual(str(context.exception), "Pi produced no assistant message")

    def test_model_error_raises_with_provider_message(self):
        events = [message_end("assistant", "", "error", "403 INSUFFICIENT_BALANCE")]
        with self.assertRaises(pi_cli.PiModelError) as context:
            pi_cli.final_assistant_text(events)
        self.assertIn("stopReason=error", str(context.exception))
        self.assertIn("403 INSUFFICIENT_BALANCE", str(context.exception))

    def test_aborted_turn_raises(self):
        with self.assertRaises(pi_cli.PiModelError):
            pi_cli.final_assistant_text([message_end("assistant", "partial", "aborted")])

    def test_missing_message_reports_retry_markers(self):
        events = [
            {"type": "auto_retry_start", "attempt": 1, "maxAttempts": 3, "errorMessage": "529 overloaded"},
            {"type": "auto_retry_end", "success": False, "attempt": 3, "finalError": "529 overloaded"},
        ]
        with self.assertRaises(pi_cli.PiModelError) as context:
            pi_cli.final_assistant_text(events)
        self.assertIn("529 overloaded", str(context.exception))
        self.assertIn("retries exhausted", str(context.exception))

    def test_blank_text_raises(self):
        with self.assertRaises(pi_cli.PiModelError) as context:
            pi_cli.final_assistant_text([message_end("assistant", text_block("   "), "stop")])
        self.assertIn("no text content", str(context.exception))

    def test_error_details_collects_every_marker(self):
        events = [
            {"type": "message_update", "usage": {}, "assistantMessageEvent": {"type": "error", "reason": "error", "error": "socket hang up"}},
            {"type": "auto_retry_end", "success": False, "attempt": 3, "finalError": "socket hang up"},
            message_end("assistant", "", "error", "socket hang up"),
        ]
        details = pi_cli.error_details(events)
        self.assertEqual(len(details), 3)
        self.assertTrue(all("socket hang up" in item for item in details))


class RunPiWithStubTests(StubPiCase):
    def run_pi(self, flags=(), prompt="ping", timeout=60, **stub):
        with self.run_stub(**stub):
            return pi_cli.run_pi(prompt=prompt, cwd=self.tmp, model="stub/model", flags=flags, timeout=timeout)

    def test_echo_round_trip_with_prompt_on_stdin(self):
        result = self.run_pi(STUB_PI_TEXT="pong")
        self.assertEqual(pi_cli.final_assistant_text(result.events), "pong")
        self.assertEqual(user_message_text(result.events), "ping")
        argv = stub_record(self.env)["argv"]
        for flag in REQUIRED_FLAGS:
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--model") + 1], "stub/model")
        self.assertEqual((result.returncode, result.timed_out, result.output_lost), (0, False, False))
        self.assertIsNone(result.error_summary())

    def test_long_prompt_with_shell_metacharacters_is_untouched(self):
        result = self.run_pi(prompt=LONG_PROMPT, STUB_PI_TEXT="ok")
        self.assertEqual(user_message_text(result.events), LONG_PROMPT)
        self.assertNotIn("xxxx", " ".join(stub_record(self.env)["argv"]))

    def test_extra_flags_are_passed_through(self):
        result = self.run_pi(flags=pi_cli.ISOLATION_FLAGS)
        argv = stub_record(self.env)["argv"]
        for flag in pi_cli.ISOLATION_FLAGS:
            self.assertIn(flag, argv)

    def test_model_error_is_surfaced(self):
        result = self.run_pi(STUB_PI_MODE="error", STUB_PI_TEXT="403 INSUFFICIENT_BALANCE")
        with self.assertRaises(pi_cli.PiModelError) as context:
            pi_cli.final_assistant_text(result.events)
        self.assertIn("403 INSUFFICIENT_BALANCE", str(context.exception))

    def test_retry_exhaustion_is_surfaced(self):
        result = self.run_pi(STUB_PI_MODE="retry-fail", STUB_PI_TEXT="529 overloaded")
        with self.assertRaises(pi_cli.PiModelError):
            pi_cli.final_assistant_text(result.events)
        self.assertIn("529 overloaded", result.error_summary())

    def test_stream_without_assistant_message_raises(self):
        result = self.run_pi(STUB_PI_MODE="empty")
        with self.assertRaises(pi_cli.PiModelError):
            pi_cli.final_assistant_text(result.events)

    def test_noise_lines_do_not_break_parsing(self):
        result = self.run_pi(STUB_PI_MODE="noise", STUB_PI_TEXT="clean")
        self.assertEqual(pi_cli.final_assistant_text(result.events), "clean")

    def test_exit_after_output_reports_status_and_stderr_without_retry(self):
        result = self.run_pi(STUB_PI_MODE="exit", STUB_PI_EXIT="7", STUB_PI_TEXT="launcher exploded")
        self.assertEqual(result.returncode, 7)
        self.assertEqual(len(result.attempts), 1)
        self.assertIn("launcher exploded", result.stderr)
        self.assertIn("launcher exploded", result.error_summary())

    def test_crash_before_any_output_is_retried(self):
        result = self.run_pi(STUB_PI_MODE="crash", STUB_PI_EXIT="3", STUB_PI_TEXT="died at startup")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(len(result.attempts), 2)
        self.assertEqual(result.events, [])

    def test_retry_can_recover_when_only_the_first_attempt_fails(self):
        result = self.run_pi(STUB_PI_MODE="crash|echo", STUB_PI_EXIT="3", STUB_PI_TEXT="pong")
        self.assertEqual(pi_cli.final_assistant_text(result.events), "pong")
        self.assertEqual([attempt["returncode"] for attempt in result.attempts], [3, 0])

    def test_attempts_one_disables_retry(self):
        with self.run_stub(STUB_PI_MODE="crash", STUB_PI_EXIT="3"):
            result = pi_cli.run_pi(prompt="ping", cwd=self.tmp, model="stub/model", timeout=60, attempts=1)
        self.assertEqual(len(result.attempts), 1)

    def test_timeout_kills_the_whole_process_tree(self):
        started = time.monotonic()
        result = self.run_pi(STUB_PI_MODE="hang", STUB_PI_SLEEP="60", timeout=3)
        self.assertTrue(result.timed_out)
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(len(result.attempts), 1, "timeouts are expensive and must not be retried")
        self.assertIn("timed out", result.error_summary())
        stub_pid = stub_record(self.env)["pid"]
        deadline = time.monotonic() + 10
        while pid_alive(stub_pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertFalse(pid_alive(stub_pid), "the stub process survived the timeout")

    def test_missing_cli_raises(self):
        with mock.patch.dict(os.environ, {"PATH": ""}):
            with self.assertRaises(pi_cli.PiCliError):
                pi_cli.run_pi(prompt="ping", cwd=self.tmp)


class RunPiTextTests(StubPiCase):
    def test_runs_isolated_in_a_disposable_project(self):
        with self.run_stub(STUB_PI_TEXT="<answer>hi</answer>"):
            text, info = pi_cli.run_pi_text(prompt="ping", model="stub/model", timeout=60)
        self.assertEqual(text, "<answer>hi</answer>")
        record = stub_record(self.env)
        for flag in pi_cli.ISOLATION_FLAGS:
            self.assertIn(flag, record["argv"])
        self.assertFalse(Path(record["cwd"]).exists(), "temporary project was not removed")
        self.assertIn("elapsed_seconds", info)

    def test_temporary_project_lives_under_the_workdir_out_dir(self):
        with tempfile.TemporaryDirectory() as td, self.run_stub(STUB_PI_TEXT="<answer>hi</answer>"):
            pi_cli.run_pi_text(prompt="ping", model="stub/model", timeout=60, workdir=Path(td))
        record = stub_record(self.env)
        tmp_root = Path(td) / ".agents" / "out" / time.strftime("%Y%m%d") / "skill-creator-plus" / "tmp"
        self.assertTrue(Path(record["cwd"]).is_relative_to(tmp_root), record["cwd"])
        self.assertFalse(Path(record["cwd"]).exists(), "temporary project was not removed")

    def test_wraps_failures_as_runtime_error(self):
        with self.run_stub(STUB_PI_MODE="error", STUB_PI_TEXT="403 INSUFFICIENT_BALANCE"):
            with self.assertRaises(RuntimeError) as context:
                pi_cli.run_pi_text(prompt="ping", model="stub/model", timeout=60)
        self.assertIn("403 INSUFFICIENT_BALANCE", str(context.exception))

    def test_timeout_is_a_runtime_error(self):
        with self.run_stub(STUB_PI_MODE="hang", STUB_PI_SLEEP="60"):
            with self.assertRaises(RuntimeError) as context:
                pi_cli.run_pi_text(prompt="ping", model="stub/model", timeout=3)
        self.assertIn("did not complete", str(context.exception))


@unittest.skipUnless(os.environ.get("PI_INTEGRATION") == "1", "set PI_INTEGRATION=1 to call the real Pi CLI")
class RealPiIntegrationTests(unittest.TestCase):
    def test_real_pi_answers_through_the_shared_plumbing(self):
        workdir = Path(tempfile.mkdtemp(prefix="skill-creator-int-"))
        try:
            result = pi_cli.run_pi(
                prompt="Reply with exactly: OK-PI-CLI",
                cwd=workdir,
                model=os.environ.get("PI_MODEL", "zai-coding-plan/glm-5.3-flash"),
                flags=pi_cli.ISOLATION_FLAGS,
                timeout=180,
            )
            self.assertTrue(result.events, result.error_summary() or "no events")
            self.assertEqual(pi_cli.final_assistant_text(result.events).strip(), "OK-PI-CLI")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
