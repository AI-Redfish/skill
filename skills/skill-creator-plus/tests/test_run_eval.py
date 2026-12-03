"""run_eval: real-read detection, staging of the description under test, aggregation and the CLI."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from unittest import mock

from scripts import pi_cli
from scripts import run_eval as mod
from scripts import utils
from tests.pi_stub import StubPiCase, stub_record

SKILL_ROOT = Path(__file__).resolve().parents[1]

SINGLE_LINE = "---\nname: demo\ndescription: Old one liner\n---\n# Body\n"
CRLF_BLOCK = "---\r\nname: demo\r\ndescription: >-\r\n  First line\r\n  second line\r\nlicense: MIT\r\n---\r\n# Body\r\n"
NO_DESCRIPTION = "---\nname: demo\n---\nBody\n"


def write_exact(path: Path, text: str) -> None:
    """Write text byte for byte (the fixtures deliberately mix LF and CRLF)."""
    path.write_bytes(text.encode("utf-8"))


def read_event(path, tool="read"):
    return {"type": "tool_execution_start", "toolCallId": "c1", "toolName": tool, "args": {"path": path}}


class SkillReadDetectedTests(unittest.TestCase):
    def setUp(self):
        self.workdir = Path(tempfile.gettempdir()) / "eval-project"  # files need not exist
        self.skill_file = self.workdir / ".agents" / "skills" / "demo" / "SKILL.md"

    def test_absolute_path_matches(self):
        self.assertTrue(mod.skill_read_detected([read_event(str(self.skill_file))], self.skill_file, self.workdir))

    def test_relative_path_is_resolved_against_the_project(self):
        self.assertTrue(mod.skill_read_detected([read_event(".agents/skills/demo/SKILL.md")], self.skill_file, self.workdir))

    def test_case_and_separator_differences_follow_the_platform(self):
        odd = str(self.skill_file).replace("\\", "/")
        if os.name == "nt":
            odd = odd.upper()
        self.assertTrue(mod.skill_read_detected([read_event(odd)], self.skill_file, self.workdir))

    def test_other_file_does_not_count(self):
        other = self.workdir / ".agents" / "skills" / "demo" / "references" / "guide.md"
        self.assertFalse(mod.skill_read_detected([read_event(str(other))], self.skill_file, self.workdir))

    def test_only_read_tool_calls_count(self):
        self.assertFalse(mod.skill_read_detected([read_event(str(self.skill_file), tool="bash")], self.skill_file, self.workdir))

    def test_malformed_events_are_ignored(self):
        events = [
            None,
            "junk",
            {"type": "tool_execution_start", "toolName": "read"},
            {"type": "tool_execution_start", "toolName": "read", "args": {"path": ""}},
        ]
        self.assertFalse(mod.skill_read_detected(events, self.skill_file, self.workdir))


class ReplaceFrontmatterDescriptionTests(unittest.TestCase):
    def test_replaces_a_single_line_value_and_keeps_everything_else(self):
        out = utils.replace_frontmatter_description(SINGLE_LINE, 'New 短描述 with "quotes"')
        self.assertEqual(out, '---\nname: demo\ndescription: "New 短描述 with \\"quotes\\""\n---\n# Body\n')
        self.assertEqual(utils.parse_frontmatter(out), ("demo", 'New 短描述 with "quotes"'))

    def test_replaces_a_block_scalar_and_swallows_its_continuation_lines(self):
        out = utils.replace_frontmatter_description(CRLF_BLOCK, "Replacement")
        self.assertNotIn("\n", out.replace("\r\n", ""), "CRLF files stay CRLF")
        self.assertNotIn("First line", out)
        self.assertIn("license: MIT\r\n", out)
        self.assertEqual(utils.parse_frontmatter(out), ("demo", "Replacement"))

    def test_adds_the_field_when_missing(self):
        out = utils.replace_frontmatter_description(NO_DESCRIPTION, "Added")
        self.assertEqual(utils.parse_frontmatter(out), ("demo", "Added"))
        self.assertTrue(out.startswith("---\ndescription: \"Added\"\nname: demo\n"))

    def test_a_multiline_description_becomes_one_quoted_line(self):
        out = utils.replace_frontmatter_description(SINGLE_LINE, "Line one.\nLine two: with colon #hash")
        self.assertEqual(len(out.split("\n")), len(SINGLE_LINE.split("\n")), "still one line in the file")
        self.assertEqual(utils.parse_frontmatter(out), ("demo", "Line one.\nLine two: with colon #hash"))

    def test_rejects_content_without_frontmatter(self):
        with self.assertRaises(ValueError):
            utils.replace_frontmatter_description("# no frontmatter\n", "x")


class StageSkillTests(StubPiCase):
    def test_without_a_source_writes_a_stub_from_the_description(self):
        target = self.tmp / "proj" / ".agents" / "skills" / "demo"
        mod.stage_skill(target, "demo", "Use for demos.\nSecond line", None)
        name, description, _ = utils.parse_skill_md(target)
        self.assertEqual((name, description), ("demo", "Use for demos. Second line"))
        self.assertEqual(sorted(p.name for p in target.iterdir()), ["SKILL.md"])

    def test_with_a_source_copies_the_tree_and_rewrites_only_the_description(self):
        source = self.tmp / "source-skill"
        (source / "scripts" / "__pycache__").mkdir(parents=True)
        write_exact(source / "SKILL.md", CRLF_BLOCK)
        write_exact(source / "scripts" / "tool.py", "print('hi')\n")
        (source / "scripts" / "__pycache__" / "tool.cpython-312.pyc").write_bytes(b"\x00")

        target = self.tmp / "proj" / ".agents" / "skills" / "demo"
        mod.stage_skill(target, "demo", "Proposed description", source / "SKILL.md")

        staged = (target / "SKILL.md").read_bytes().decode("utf-8")
        self.assertEqual(utils.parse_frontmatter(staged), ("demo", "Proposed description"))
        self.assertIn('description: "Proposed description"\r\nlicense: MIT\r\n', staged)
        self.assertTrue(staged.endswith("---\r\n# Body\r\n"), "body untouched, newline style preserved")
        self.assertEqual((target / "scripts" / "tool.py").read_bytes(), b"print('hi')\n", "LF files are not rewritten to CRLF")
        self.assertFalse((target / "scripts" / "__pycache__").exists(), "bytecode is not staged")

    def test_leading_bom_is_tolerated(self):
        source = self.tmp / "bom"
        source.mkdir()
        (source / "SKILL.md").write_bytes(b"\xef\xbb\xbf" + SINGLE_LINE.encode("utf-8"))
        target = self.tmp / "proj" / ".agents" / "skills" / "demo"
        mod.stage_skill(target, "demo", "New", source)
        self.assertEqual(utils.parse_skill_md(target)[:2], ("demo", "New"))

    def test_identical_description_leaves_the_file_untouched(self):
        source = self.tmp / "same"
        source.mkdir()
        write_exact(source / "SKILL.md", CRLF_BLOCK)
        target = self.tmp / "proj" / ".agents" / "skills" / "demo"
        mod.stage_skill(target, "demo", "First line second line", source)
        self.assertEqual((target / "SKILL.md").read_bytes(), (source / "SKILL.md").read_bytes())


class RunSingleQueryStubTests(StubPiCase):
    def run_query(self, timeout=60, **stub):
        with self.run_stub(**stub):
            return mod.run_single_query("make me a skill", "demo", "Use for demos.", timeout, str(self.tmp), "stub/model", None)

    def test_read_of_the_staged_skill_file_is_a_trigger(self):
        outcome = self.run_query(STUB_PI_MODE="toolread", STUB_PI_READ_PATH=".agents/skills/demo/SKILL.md")
        self.assertTrue(outcome.triggered)
        self.assertIsNone(outcome.error)

    def test_reading_something_else_is_not_a_trigger(self):
        outcome = self.run_query(STUB_PI_MODE="toolread", STUB_PI_READ_PATH="README.md")
        self.assertEqual((outcome.triggered, outcome.error), (False, None))

    def test_the_project_is_disposable_and_blocked_commands_are_shadowed(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {mod.SANDBOX_ROOT_ENV: root}):
            self.run_query(STUB_PI_TEXT="no")
            record = stub_record(self.env)
            self.assertTrue(Path(record["cwd"]).is_relative_to(root), "sandbox created under the dedicated root")
            self.assertEqual(sorted(os.listdir(root)), [], "nothing left under the root afterwards")
        self.assertFalse(Path(record["cwd"]).exists(), "temporary project was not removed")
        argv = record["argv"]
        self.assertIn("--approve", argv)
        self.assertNotIn("--tools", argv, "the agent keeps the normal tool set")
        for flag in ("--no-tools", "--no-skills", "--no-context-files"):
            self.assertNotIn(flag, argv, "the eval run needs tools and the skill")
        first_on_path = record["path_head"].split(os.pathsep)[0]
        self.assertTrue(first_on_path.endswith(".bin"), first_on_path)
        self.assertFalse(Path(first_on_path).exists(), "stand-in directory is removed with the project")

    def test_model_error_is_reported_as_an_incomplete_run(self):
        outcome = self.run_query(STUB_PI_MODE="error", STUB_PI_TEXT="403 INSUFFICIENT_BALANCE")
        self.assertEqual(outcome.triggered, False)
        self.assertIn("403 INSUFFICIENT_BALANCE", outcome.error)

    def test_crash_without_output_is_an_incomplete_run(self):
        outcome = self.run_query(STUB_PI_MODE="crash", STUB_PI_TEXT="launcher exploded")
        self.assertIn("launcher exploded", outcome.error)
        self.assertIn("no events", outcome.error)

    def test_timeout_without_progress_is_an_incomplete_run(self):
        outcome = self.run_query(timeout=5, STUB_PI_MODE="stall", STUB_PI_SLEEP="60")
        self.assertEqual((outcome.triggered, outcome.error, outcome.worked_until_timeout), (False, "timed out", False))

    def test_timeout_after_working_is_a_valid_non_trigger(self):
        outcome = self.run_query(timeout=5, STUB_PI_MODE="hang", STUB_PI_SLEEP="60")
        self.assertEqual((outcome.triggered, outcome.error, outcome.worked_until_timeout), (False, None, True))


class SandboxRootTests(StubPiCase):
    """Sandbox root follows rule 10: env override, else <workdir>/.agents/out/YYYYMMDD/skill-creator-plus/eval-sandboxes; never TEMP."""

    def test_env_override_wins_over_workdir(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {mod.SANDBOX_ROOT_ENV: root}):
            self.assertEqual(Path(mod._sandbox_root(self.tmp / "nowhere")), Path(root))

    def test_defaults_to_dated_out_dir_under_workdir(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(mod.SANDBOX_ROOT_ENV, None)
            root = Path(mod._sandbox_root(self.tmp))
        expected = self.tmp / ".agents" / "out" / time.strftime("%Y%m%d") / "skill-creator-plus" / "eval-sandboxes"
        self.assertEqual(root, expected)
        self.assertTrue(root.is_dir(), "root is created eagerly")

    def test_unwritable_workdir_is_a_runtime_error(self):
        blocker = self.tmp / "file-not-dir"
        blocker.write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ):
            os.environ.pop(mod.SANDBOX_ROOT_ENV, None)
            with self.assertRaises(RuntimeError):
                mod._sandbox_root(blocker)

    def test_single_query_stays_inside_the_resolved_root(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(mod.SANDBOX_ROOT_ENV, None)
            root = Path(mod._sandbox_root(self.tmp))
        with self.run_stub(STUB_PI_TEXT="no"):
            outcome = mod.run_single_query("make me a skill", "demo", "Use for demos.", 60, str(self.tmp), "stub/model", None,
                                           sandbox_root=str(root))
        self.assertIsNone(outcome.error)
        record = stub_record(self.env)
        self.assertTrue(Path(record["cwd"]).is_relative_to(root), record["cwd"])
        self.assertEqual(sorted(os.listdir(root)), [], "nothing left under the root afterwards")


class SandboxBinTests(unittest.TestCase):
    """Fail-fast stand-ins for interpreters/package tools the agent under test must not run."""

    def run_via(self, launcher, command, bin_dir):
        env = {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")}
        return subprocess.run([*launcher, command], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env, cwd=tempfile.gettempdir())

    def test_every_blocked_command_has_a_stand_in(self):
        with tempfile.TemporaryDirectory() as td:
            bin_dir = mod.stage_sandbox_bin(Path(td) / "bin")
            names = {p.name for p in bin_dir.iterdir()}
            for name in mod.SANDBOX_BLOCKED_COMMANDS:
                self.assertIn(name, names, name)
                if os.name == "nt":
                    self.assertIn(name + ".cmd", names, name)

    @unittest.skipUnless(os.name == "nt", "cmd.exe stand-ins are Windows specific")
    def test_cmd_exe_gets_the_notice_and_failure(self):
        with tempfile.TemporaryDirectory() as td:
            bin_dir = mod.stage_sandbox_bin(Path(td) / "bin")
            proc = self.run_via(["cmd", "/c"], "python -m scripts.run_eval --help", bin_dir)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("not available in this throwaway project", proc.stderr)

    def test_posix_shell_gets_the_notice_and_failure(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash not available")
        with tempfile.TemporaryDirectory() as td:
            bin_dir = mod.stage_sandbox_bin(Path(td) / "bin")
            proc = self.run_via([bash, "-c"], "git --version; uv --version", bin_dir)
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            self.assertIn("'git' is not available", proc.stderr)
            self.assertIn("'uv' is not available", proc.stderr)

    def test_unblocked_commands_still_resolve_normally(self):
        with tempfile.TemporaryDirectory() as td:
            bin_dir = mod.stage_sandbox_bin(Path(td) / "bin")
            env = {**os.environ, "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", "")}
            self.assertNotEqual(shutil.which("node"), None)
            self.assertTrue(Path(shutil.which("node")).parent != bin_dir)
            _ = env


class RunErrorTests(unittest.TestCase):
    """Why a run did not complete cleanly: reported unless the skill was already read."""

    @staticmethod
    def result(**fields):
        return pi_cli.PiResult(**fields)

    def test_clean_run_has_no_error(self):
        self.assertIsNone(mod._run_error(self.result(events=[{"type": "agent_end"}]), triggered=False))

    def test_model_error_is_reported(self):
        events = [{"type": "auto_retry_end", "success": False, "finalError": "529 overloaded"}]
        self.assertEqual(mod._run_error(self.result(events=events), triggered=False), "automatic retries exhausted: 529 overloaded")

    def test_a_read_before_the_error_still_makes_a_valid_sample(self):
        events = [{"type": "auto_retry_end", "success": False, "finalError": "529 overloaded"}]
        self.assertIsNone(mod._run_error(self.result(events=events), triggered=True))

    def test_timeout_lost_pipe_and_empty_stream_are_distinguished(self):
        self.assertEqual(mod._run_error(self.result(events=[], timed_out=True), False), "timed out")
        self.assertIsNone(mod._run_error(self.result(events=[], timed_out=True), True))
        worked = [{"type": "message_end", "message": {"role": "assistant", "stopReason": "toolUse",
                  "content": [{"type": "toolcall", "id": "c", "toolName": "bash", "arguments": {}}]}}]
        self.assertIsNone(mod._run_error(self.result(events=worked, timed_out=True), False),
                          "an agent that worked without reading the skill is a valid non-trigger")
        self.assertEqual(
            mod._run_error(self.result(events=[], output_lost=True, read_errors=["stdout: OSError: 232"]), False),
            "stdout pipe lost: stdout: OSError: 232",
        )
        self.assertEqual(
            mod._run_error(self.result(events=[], returncode=1, stderr="boom\n"), False),
            "no events (exit code 1); stderr: boom",
        )


def scripted_worker(triggered_if, failures=None):
    """A stand-in for run_single_query.

    Triggers for queries starting with ``triggered_if``. ``failures`` maps a query
    to how many of its runs (counted from the first) end as incomplete.
    """
    remaining = dict(failures or {})

    def worker(query, *args, **kwargs):
        if remaining.get(query, 0) > 0:
            remaining[query] -= 1
            return mod.QueryOutcome(triggered=False, error="timed out")
        return mod.QueryOutcome(triggered=query.startswith(triggered_if))

    return worker


class RunEvalAggregationTests(unittest.TestCase):
    EVAL_SET = [
        {"query": "pos: build a skill", "should_trigger": True},
        {"query": "neg: write a script", "should_trigger": False},
    ]

    def eval_with(self, worker, runs=4, threshold=0.5, **kwargs):
        return mod.run_eval(self.EVAL_SET, "demo", "d", num_workers=2, timeout=1, project_root=Path("."), runs_per_query=runs,
                            trigger_threshold=threshold, model=None, skill_source=None, worker=worker, **kwargs)

    def test_rates_and_pass_fail(self):
        output = self.eval_with(scripted_worker("pos:"))
        self.assertEqual(output["summary"], {"total": 2, "passed": 2, "failed": 0, "errors": 0})
        self.assertEqual([r["trigger_rate"] for r in output["results"]], [1.0, 0.0])

    def test_incomplete_runs_are_excluded_from_the_rate_and_counted(self):
        worker = scripted_worker("pos:", failures={"pos: build a skill": 1})
        output = self.eval_with(worker)
        positive = output["results"][0]
        self.assertEqual((positive["triggers"], positive["runs"], positive["errors"]), (3, 3, 1))
        self.assertEqual(positive["trigger_rate"], 1.0)
        self.assertEqual(output["summary"]["errors"], 1, "only the first run of that query is incomplete")

    def test_a_query_with_no_completed_run_never_passes(self):
        def worker(*args, **kwargs):
            return mod.QueryOutcome(triggered=False, error="timed out")

        output = self.eval_with(worker)
        self.assertEqual([r["pass"] for r in output["results"]], [False, False])
        self.assertEqual([r["runs"] for r in output["results"]], [0, 0])

    def test_threshold_is_applied(self):
        output = self.eval_with(scripted_worker("impossible"), threshold=0.0)
        # 0.0 >= 0.0 passes for the positive query; 0.0 < 0.0 is False for the negative one
        self.assertEqual([r["pass"] for r in output["results"]], [True, False])

    def test_worker_crash_becomes_an_incomplete_run(self):
        def worker(*args, **kwargs):
            raise RuntimeError("pickling exploded")

        output = self.eval_with(worker)
        self.assertEqual(output["summary"]["errors"], 8)
        self.assertEqual(output["summary"]["passed"], 0)

    def test_timed_out_untriggered_runs_are_counted(self):
        def worker(query, *args, **kwargs):
            if query.startswith("neg:"):
                return mod.QueryOutcome(triggered=False, worked_until_timeout=True)
            return mod.QueryOutcome(triggered=True)

        output = self.eval_with(worker, runs=2)
        self.assertEqual(output["results"][1]["timed_out_untriggered"], 2)
        self.assertEqual(output["summary"]["errors"], 0)
        self.assertEqual(output["summary"]["passed"], 2)

    def test_broken_pool_resubmits_unfinished_runs(self):
        """A worker process dying abruptly must not cost samples: unfinished runs go to a fresh pool."""
        state = {"died": 0, "calls": 0}

        def worker(query, *args, **kwargs):
            state["calls"] += 1
            if query.startswith("pos:") and state["died"] == 0:
                state["died"] = 1
                raise BrokenProcessPool("A process in the process pool was terminated abruptly")
            return mod.QueryOutcome(triggered=query.startswith("pos:"))

        with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            output = self.eval_with(worker)
        self.assertIn("resubmitting on a fresh pool", stderr.getvalue())
        self.assertEqual(output["summary"], {"total": 2, "passed": 2, "failed": 0, "errors": 0})
        self.assertEqual(state["calls"], 9, "8 runs plus the one that was resubmitted")

    def test_runs_still_unfinished_after_the_last_attempt_are_reported(self):
        def worker(*args, **kwargs):
            raise BrokenProcessPool("died")

        with mock.patch("sys.stderr", new_callable=io.StringIO):
            output = self.eval_with(worker, runs=2)
        self.assertEqual(output["summary"]["errors"], 4)
        self.assertEqual([r["runs"] for r in output["results"]], [0, 0])
        for r in output["results"]:
            self.assertTrue(any("died repeatedly" in detail for detail in r["error_details"]), r["error_details"])

    def test_error_details_list_distinct_reasons(self):
        worker = scripted_worker("pos:", failures={"pos: build a skill": 1})
        output = self.eval_with(worker, runs=2)
        self.assertEqual(output["results"][0]["error_details"], ["timed out"])
        self.assertEqual(output["results"][1]["error_details"], [])

    def test_checkpoint_then_resume_runs_only_the_rest(self):
        with tempfile.TemporaryDirectory() as td:
            checkpoint = Path(td) / "eval.checkpoint.json"
            worker = scripted_worker("pos:")
            first = self.eval_with(worker, runs=4, checkpoint=checkpoint)
            self.assertEqual(first["summary"]["errors"], 0)
            saved = json.loads(checkpoint.read_text(encoding="utf-8"))
            self.assertEqual({q: len(r) for q, r in saved.items()}, {"pos: build a skill": 4, "neg: write a script": 4})
            self.assertFalse(checkpoint.with_suffix(".json.tmp").exists(), "atomic write leaves no temp file")
            # a second session only needs the runs that are missing
            with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                second = self.eval_with(worker, runs=6, checkpoint=checkpoint, resume=True)
            self.assertIn("Resuming: 8 finished run(s)", stderr.getvalue())
            self.assertEqual([r["runs"] for r in second["results"]], [6, 6])
            self.assertEqual(second["summary"]["errors"], 0)

    def test_resume_without_checkpoint_starts_fresh(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                output = self.eval_with(scripted_worker("pos:"), runs=2, checkpoint=Path(td) / "none.json", resume=True)
            self.assertIn("starting fresh", stderr.getvalue())
            self.assertEqual([r["runs"] for r in output["results"]], [2, 2])


class RunEvalCliTests(StubPiCase):
    def test_cli_runs_through_the_real_process_pool(self):
        skill_dir = self.tmp / "demo-skill"
        skill_dir.mkdir()
        write_exact(skill_dir / "SKILL.md", "---\nname: demo\ndescription: Old\n---\nBody\n")
        eval_file = self.tmp / "eval-set.json"
        eval_file.write_text(json.dumps([
            {"query": "make me a skill", "should_trigger": True},
            {"query": "write a fibonacci", "should_trigger": False},
        ]), encoding="utf-8")
        captured = self.tmp / "captured-skill.md"

        child_env = os.environ.copy()
        child_env.update(self.stub_env(
            STUB_PI_MODE="toolread", STUB_PI_READ_PATH=".agents/skills/demo/SKILL.md",
            STUB_PI_CAPTURE_PATH=".agents/skills/demo/SKILL.md", STUB_PI_CAPTURE_FILE=str(captured),
        ))
        child_env["PATH"] = self.path_with_stub()
        child_env["PYTHONUTF8"] = "1"
        completed = subprocess.run(
            [sys.executable, "-m", "scripts.run_eval", "--eval-set", str(eval_file), "--skill-path", str(skill_dir),
             "--description", "Proposed description", "--model", "stub/model", "--runs-per-query", "2",
             "--num-workers", "2", "--timeout", "60", "--verbose"],
            cwd=SKILL_ROOT, env=child_env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        output = json.loads(completed.stdout)
        self.assertEqual(output["description"], "Proposed description")
        # The stub reads the skill for every query, so the positive passes and the negative fails.
        self.assertEqual(output["summary"]["passed"], 1)
        self.assertEqual(output["summary"]["errors"], 0, completed.stderr)
        self.assertNotIn("Warning", completed.stderr)

        staged = captured.read_text(encoding="utf-8")
        self.assertIn('description: "Proposed description"', staged, "--description must reach the staged SKILL.md")
        self.assertIn("name: demo", staged)
        self.assertIn("Body", staged)


if __name__ == "__main__":
    unittest.main()
