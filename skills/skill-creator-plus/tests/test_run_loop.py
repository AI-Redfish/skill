"""run_loop: the default live-report location follows the dated workspace convention (rule 12)."""

import tempfile
import time
import unittest
from pathlib import Path

from scripts import run_loop as mod


class DefaultReportPathTests(unittest.TestCase):
    def test_report_goes_to_dated_workspace_reports_dir(self):
        with tempfile.TemporaryDirectory() as td:
            path = mod.default_report_path(Path(td), "demo", "20261203_120000")
            expected = (Path(td) / ".agents" / "out" / time.strftime("%Y%m%d")
                        / "demo-workspace" / "reports" / "skill_description_report_demo_20261203_120000.html")
            self.assertEqual(path, expected)
            self.assertTrue(path.parent.is_dir(), "reports directory is created")


if __name__ == "__main__":
    unittest.main()
