"""test_tmp_files.py — 临时文件位置（规则 11）：<项目>/.agents/out/YYYYMMDD/zentao-bugfix/tmp/，不落系统 TEMP。"""

import importlib.util
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
_spec = importlib.util.spec_from_file_location("routed_routes_tmpfiles", SCRIPTS / "bugfix_routes.py")
routes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(routes)


def _expected(project):
    return Path(project).resolve() / ".agents" / "out" / time.strftime("%Y%m%d") / "zentao-bugfix" / "tmp"


class TmpRootTests(unittest.TestCase):
    def test_tmp_root_is_under_project_out_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = routes.tmp_root(td)
            self.assertEqual(root, _expected(td))
            self.assertTrue(root.is_dir(), "目录已创建")


class PushPrTempFileTests(unittest.TestCase):
    def test_dry_run_body_file_lands_in_project_tmp(self):
        with tempfile.TemporaryDirectory() as td, \
                patch.object(routes.tempfile, "mkstemp", wraps=tempfile.mkstemp) as mkstemp, \
                patch.object(routes, "_pr_backend_command", return_value=(["pr", "create"], "test")):
            result = routes._push_and_create_pr(Path(td), {}, "origin", "fix/101", "main", "标题", "正文", False, "abc",
                                                dry_run=True)
        self.assertEqual(result["status"], "dry_run")
        self.assertTrue(mkstemp.call_args.kwargs.get("dir"), "mkstemp 必须带 dir=，不得落系统 TEMP")
        self.assertTrue(Path(mkstemp.call_args.kwargs["dir"]).is_relative_to(_expected(td)),
                        mkstemp.call_args.kwargs["dir"])


if __name__ == "__main__":
    unittest.main()
