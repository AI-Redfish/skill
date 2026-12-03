"""improve_description: tag parsing, the over-limit rewrite, failure handling, transcripts and the CLI."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from scripts import improve_description as mod
from tests.pi_stub import StubPiCase, stub_record, stub_stdin

SKILL_ROOT = Path(__file__).resolve().parents[1]

SKILL_CONTENT = "---\nname: demo\ndescription: old description\n---\n# Demo\n\nbody of the skill\n"

EVAL_RESULTS = {
    "skill_name": "demo",
    "description": "old description",
    "results": [
        {"query": "please turn my notes into a skill", "should_trigger": True, "trigger_rate": 0.0, "triggers": 0, "runs": 3, "pass": False},
        {"query": "write a fibonacci function", "should_trigger": False, "trigger_rate": 0.0, "triggers": 0, "runs": 3, "pass": True},
    ],
    "summary": {"total": 2, "passed": 1, "failed": 1},
}

HISTORY = [
    {
        "description": "previous attempt",
        "train_passed": 1,
        "train_total": 2,
        "results": [
            {"query": "older failing query", "should_trigger": True, "triggers": 1, "runs": 3, "pass": False},
        ],
    }
]


def improve(**overrides):
    kwargs = dict(
        skill_name="demo",
        skill_content=SKILL_CONTENT,
        current_description="old description",
        eval_results=EVAL_RESULTS,
        history=[],
        model="stub/model",
    )
    kwargs.update(overrides)
    return mod.improve_description(**kwargs)


class ParseDescriptionTests(unittest.TestCase):
    def test_prefers_the_tag_block_and_strips_whitespace(self):
        text = 'Sure!\n<new_description>\n  Use this skill for X.  \n</new_description>\nThanks'
        self.assertEqual(mod.parse_description(text), "Use this skill for X.")

    def test_removes_exactly_one_pair_of_surrounding_quotes(self):
        self.assertEqual(mod.parse_description('<new_description>"Use for X."</new_description>'), "Use for X.")
        self.assertEqual(mod.parse_description('<new_description>Use for "X"</new_description>'), 'Use for "X"')

    def test_unclosed_tag_takes_the_remainder(self):
        self.assertEqual(mod.parse_description("<new_description>Use this skill for Y"), "Use this skill for Y")

    def test_falls_back_to_the_whole_text(self):
        self.assertEqual(mod.parse_description('  "Use this skill for Z"  '), "Use this skill for Z")


class ImproveDescriptionStubTests(StubPiCase):
    def test_returns_parsed_description_and_writes_transcript(self):
        log_dir = self.tmp / "logs"
        with self.run_stub(STUB_PI_TEXT="<new_description>\nUse this skill for demo tasks.\n</new_description>"):
            result = improve(log_dir=log_dir, iteration=1)

        self.assertEqual(result, "Use this skill for demo tasks.")
        transcript = json.loads((log_dir / "improve_iter_1.json").read_text(encoding="utf-8"))
        self.assertEqual(transcript["backend"], "pi")
        self.assertEqual(transcript["model"], "stub/model")
        self.assertFalse(transcript["over_limit"])
        self.assertEqual(transcript["final_description"], result)
        self.assertIn("elapsed_seconds", transcript["call"])
        self.assertNotIn("rewrite_prompt", transcript, "no rewrite expected under the limit")

        argv = stub_record(self.env)["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "stub/model")
        for flag in mod.pi_cli.ISOLATION_FLAGS:
            self.assertIn(flag, argv)

    def test_prompt_reaches_the_model_verbatim_and_names_the_failures(self):
        with self.run_stub(STUB_PI_TEXT="ok"):
            improve(log_dir=self.tmp, iteration=1)
        prompt = json.loads((self.tmp / "improve_iter_1.json").read_text(encoding="utf-8"))["prompt"]
        self.assertEqual(stub_stdin(self.env), prompt, "stdin must carry the prompt byte for byte")
        self.assertIn("FAILED TO TRIGGER", prompt)
        self.assertIn("please turn my notes into a skill", prompt)
        self.assertNotIn("FALSE TRIGGERS", prompt, "no false trigger in these eval results")
        self.assertNotIn("write a fibonacci function", prompt, "passing queries are not listed")
        self.assertIn("body of the skill", prompt)
        self.assertIn("agent skill", prompt)
        self.assertNotIn("Claude", prompt)

    def test_history_is_included_as_previous_attempts(self):
        with self.run_stub(STUB_PI_TEXT="ok"):
            improve(history=HISTORY, log_dir=self.tmp, iteration=2)
        prompt = json.loads((self.tmp / "improve_iter_2.json").read_text(encoding="utf-8"))["prompt"]
        self.assertIn("PREVIOUS ATTEMPTS", prompt)
        self.assertIn("previous attempt", prompt)
        self.assertIn("older failing query", prompt)
        self.assertIn("Train: 1/2", prompt)

    def test_test_results_are_part_of_the_score_line(self):
        test_results = {"summary": {"passed": 1, "total": 1}, "results": []}
        with self.run_stub(STUB_PI_TEXT="ok"):
            improve(test_results=test_results, log_dir=self.tmp)
        prompt = json.loads((self.tmp / "improve_iter_unknown.json").read_text(encoding="utf-8"))["prompt"]
        self.assertIn("Train: 1/2, Test: 1/1", prompt)

    def test_over_limit_description_is_rewritten_once(self):
        too_long = "<new_description>" + "word " * 250 + "</new_description>"
        self.assertGreater(len(too_long), mod.DESCRIPTION_LIMIT)
        sequence = self.tmp / "sequence.json"
        sequence.write_text(json.dumps([too_long, "<new_description>Short.</new_description>"]), encoding="utf-8")
        log_dir = self.tmp / "logs"
        with self.run_stub(STUB_PI_MODE="sequence", STUB_PI_SEQUENCE_FILE=str(sequence)):
            result = improve(log_dir=log_dir, iteration=3)

        self.assertEqual(result, "Short.")
        transcript = json.loads((log_dir / "improve_iter_3.json").read_text(encoding="utf-8"))
        self.assertTrue(transcript["over_limit"])
        self.assertGreater(transcript["char_count"], mod.DESCRIPTION_LIMIT)
        self.assertEqual(transcript["rewrite_description"], "Short.")
        self.assertLessEqual(transcript["rewrite_char_count"], mod.DESCRIPTION_LIMIT)
        self.assertIn("1024-character hard limit", transcript["rewrite_prompt"])
        self.assertIn(transcript["parsed_description"].strip('"'), transcript["rewrite_prompt"], "the rewrite quotes the too-long attempt")
        self.assertIn("rewrite_call", transcript)

    def test_model_error_raises_instead_of_returning_garbage(self):
        with self.run_stub(STUB_PI_MODE="error", STUB_PI_TEXT="403 INSUFFICIENT_BALANCE"):
            with self.assertRaises(RuntimeError) as context:
                improve()
        self.assertIn("403 INSUFFICIENT_BALANCE", str(context.exception))
        self.assertFalse((self.tmp / "logs").exists(), "nothing is logged for a failed call")

    def test_cli_prints_description_and_history_as_json(self):
        skill_dir = self.tmp / "demo-skill"
        skill_dir.mkdir()
        (skill_dir / "SKILL.md").write_text(SKILL_CONTENT, encoding="utf-8")
        eval_file = self.tmp / "eval-result.json"
        eval_file.write_text(json.dumps(EVAL_RESULTS), encoding="utf-8")

        child_env = os.environ.copy()
        child_env.update(self.stub_env(STUB_PI_TEXT="<new_description>Cli description.</new_description>"))
        child_env["PATH"] = self.path_with_stub()
        child_env["PYTHONUTF8"] = "1"
        completed = subprocess.run(
            [sys.executable, "-m", "scripts.improve_description", "--eval-results", str(eval_file),
             "--skill-path", str(skill_dir), "--model", "stub/model", "--timeout", "60"],
            cwd=SKILL_ROOT, env=child_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["description"], "Cli description.")
        self.assertEqual(payload["history"][0]["description"], "old description")
        self.assertEqual(payload["history"][0]["total"], 2)


class CallPiWorkdirTests(unittest.TestCase):
    def test_forwards_workdir_to_run_pi_text(self):
        with mock.patch.object(mod.pi_cli, "run_pi_text", return_value=("x", {})) as call:
            mod._call_pi("prompt", "model", 60, Path("D:/ws"))
        self.assertEqual(call.call_args.kwargs["workdir"], Path("D:/ws"))


if __name__ == "__main__":
    unittest.main()
