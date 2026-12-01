"""generate_report: the run_loop HTML report must render every shape run_loop emits."""

import unittest

from scripts import generate_report


def history_entry(test_results):
    row = {"query": "q", "should_trigger": True, "triggers": 3, "runs": 3, "pass": True}
    return {
        "iteration": 1,
        "description": "desc",
        "train_passed": 1, "train_failed": 0, "train_total": 1,
        "train_results": [row],
        "test_passed": None if test_results is None else 1,
        "test_total": None if test_results is None else 1,
        "test_results": test_results,
        "passed": 1, "failed": 0, "total": 1, "results": [row],
    }


def loop_output(history):
    return {
        "exit_reason": "max_iterations (1)",
        "original_description": "orig",
        "best_description": "desc",
        "best_score": "1/1",
        "best_train_score": "1/1",
        "best_test_score": None,
        "final_description": "desc",
        "iterations_run": len(history),
        "holdout": 0 if history[0]["test_results"] is None else 0.4,
        "train_size": 1, "test_size": 0 if history[0]["test_results"] is None else 1,
        "history": history,
    }


class GenerateHtmlTests(unittest.TestCase):
    def test_holdout_zero_renders_without_test_set(self):
        """run_loop --holdout 0 stores test_results=None; this used to raise TypeError after the whole eval."""
        html = generate_report.generate_html(loop_output([history_entry(None)]), skill_name="demo")
        self.assertIn("demo", html)
        self.assertNotIn("test_results", html)

    def test_holdout_with_test_set_renders(self):
        html = generate_report.generate_html(loop_output([history_entry([{"query": "t", "should_trigger": False, "triggers": 0, "runs": 2, "pass": True}])]),
                                             skill_name="demo")
        self.assertIn("t", html)


if __name__ == "__main__":
    unittest.main()
