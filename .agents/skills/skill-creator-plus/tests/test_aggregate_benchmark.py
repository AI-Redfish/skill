"""aggregate_benchmark: honest numbers when there is no baseline or run counts differ."""

import json
import tempfile
import unittest
from pathlib import Path

from scripts import aggregate_benchmark as ab


def write_run(config_dir: Path, passed: bool, tokens: int = 1000, duration_ms: int = 2000) -> None:
    run = config_dir / "run-1"
    run.mkdir(parents=True)
    (run / "grading.json").write_text(json.dumps({
        "summary": {"pass_rate": 1.0 if passed else 0.0, "passed": 1 if passed else 0, "failed": 0 if passed else 1, "total": 1},
        "expectations": [{"text": "t", "passed": passed, "evidence": "e"}],
    }), encoding="utf-8")
    (run / "timing.json").write_text(json.dumps({
        "total_tokens": tokens, "duration_ms": duration_ms, "total_duration_seconds": duration_ms / 1000,
    }), encoding="utf-8")


class AggregateBenchmarkTests(unittest.TestCase):
    def test_single_configuration_has_no_delta(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_run(root / "eval-1-demo" / "with_skill", passed=True)
            bench = ab.generate_benchmark(root, skill_name="demo")
            self.assertEqual(bench["metadata"]["runs_per_configuration"], 1, "the real count, not a hard-coded 3")
            self.assertEqual(bench["run_summary"]["with_skill"]["pass_rate"]["mean"], 1.0)
            self.assertEqual(bench["run_summary"]["delta"], {"pass_rate": None, "time_seconds": None, "tokens": None},
                             "without a baseline there is nothing to compare against")
            md = ab.generate_markdown(bench)
            self.assertIn("| Pass Rate | 100% ± 0% | — | — |", md)
            self.assertIn("(1 runs each per configuration)", md)
            self.assertNotIn("+1.00", md)

    def test_two_configurations_get_a_real_delta(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_run(root / "eval-1-demo" / "with_skill", passed=True, tokens=3000)
            write_run(root / "eval-1-demo" / "without_skill", passed=False, tokens=1000)
            bench = ab.generate_benchmark(root, skill_name="demo")
            delta = bench["run_summary"]["delta"]
            self.assertEqual(delta["pass_rate"], "+1.00")
            self.assertEqual(delta["tokens"], "+2000")
            self.assertEqual(bench["metadata"]["runs_per_configuration"], 1)
            md = ab.generate_markdown(bench)
            self.assertIn("| With Skill | Without Skill | Delta |", md)
            self.assertIn("| Pass Rate | 100% ± 0% | 0% ± 0% | +1.00 |", md)

    def test_uneven_run_counts_are_reported_not_smoothed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_run(root / "eval-1-demo" / "with_skill", passed=True)
            write_run(root / "eval-2-more" / "with_skill", passed=True)
            (root / "eval-2-more" / "with_skill" / "run-2").mkdir(parents=True)
            for name in ("grading.json", "timing.json"):
                (root / "eval-2-more" / "with_skill" / "run-2" / name).write_bytes(
                    (root / "eval-2-more" / "with_skill" / "run-1" / name).read_bytes())
            bench = ab.generate_benchmark(root, skill_name="demo")
            self.assertEqual(bench["metadata"]["runs_per_configuration"], "varies: with_skill=1/2")


if __name__ == "__main__":
    unittest.main()
