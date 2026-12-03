"""test_tmp_dirs.py — prd-techdoc 脚本临时目录位置（规则 11）：落到 <work-dir>/.agents/out/YYYYMMDD/prd-techdoc/tmp/，不落系统 TEMP。"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_tmpdirs = _load("_tmpdirs_mod", "_tmpdirs.py")
check_mermaid = _load("check_mermaid_mod", "check-mermaid.py")
render_html = _load("render_html_mod", "render-html.py")


def _expected(work_dir: Path) -> Path:
    return work_dir / ".agents" / "out" / time.strftime("%Y%m%d") / "prd-techdoc" / "tmp"


class TmpRootTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)

    def tearDown(self):
        self.td.cleanup()

    def test_tmp_root_is_under_work_dir_out_dir(self):
        root = _tmpdirs.tmp_root(self.root)
        self.assertEqual(root, _expected(self.root))
        self.assertTrue(root.is_dir(), "目录已创建")

    def test_tmp_root_defaults_to_cwd(self):
        cwd = os.getcwd()
        try:
            os.chdir(self.root)
            root = _tmpdirs.tmp_root()
        finally:
            os.chdir(cwd)
        self.assertEqual(root, _expected(self.root))


class CheckMermaidWiringTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.md = self.root / "doc.md"
        self.md.write_text("# t\n\n```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")

    def tearDown(self):
        self.td.cleanup()

    def test_render_outputs_land_in_work_dir_tmp(self):
        with mock.patch.object(check_mermaid, "resolve_mmdc", return_value="mmdc"), \
                mock.patch.object(check_mermaid, "run_mmdc", return_value=(0, "")), \
                mock.patch.object(sys, "argv", ["check-mermaid.py", "--md", str(self.md), "--work-dir", str(self.root)]), \
                mock.patch("sys.stdout"):
            rc = check_mermaid.main()
        self.assertEqual(rc, 0)
        self.assertTrue((_expected(self.root) / "mermaid" / "b001.mmd").is_file(), "mmd 未落在 work-dir 的 tmp/mermaid 下")


class RenderHtmlWiringTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.md = self.root / "doc.md"
        self.md.write_text("# t\n\n```mermaid\ngraph TD\n  A --> B\n```\n", encoding="utf-8")
        env_dir = self.root / ".agents" / "runtime"
        env_dir.mkdir(parents=True)
        (env_dir / ".env").write_text("CHROME_PATH=C:/fake/chrome.exe\n", encoding="utf-8")

    def tearDown(self):
        self.td.cleanup()

    def test_puppeteer_config_lands_in_work_dir_tmp(self):
        out = self.root / "doc.html"
        with mock.patch.object(sys, "argv", ["render-html.py", str(self.md), "--output", str(out),
                                             "--work-dir", str(self.root), "--no-mermaid"]), \
                mock.patch("sys.stdout"):
            rc = render_html.main()
        self.assertEqual(rc, 0)
        self.assertTrue(out.is_file())
        tmp_root = _expected(self.root)
        self.assertTrue(any(p.is_dir() and p.name.startswith("techdoc-pptr-") for p in tmp_root.iterdir()),
                        f"puppeteer 临时目录未落在 {tmp_root}")


if __name__ == "__main__":
    unittest.main()
