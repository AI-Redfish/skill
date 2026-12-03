"""配置层：.env 键值配置 + config.json 分流规则（硬切换，不读旧 routes.json）+ .gitignore 守卫。

纯临时目录，不联网、不执行 git 命令（除 gitignore 守卫用普通文件）。
"""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("config_bugfix", SCRIPTS / "bugfix.py")
bf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bf)
r = bf._routes


class EnvParsingTests(unittest.TestCase):
    def test_parse_env_comments_quotes_and_equals(self):
        text = "# 注释\nA=1\nB=\"x=y #1\"\n\nC = spaced \nBADLINE\nD=\"\"\n"
        cfg = r.parse_env(text)
        self.assertEqual(cfg, {"A": "1", "B": "x=y #1", "C": "spaced", "D": ""})

    def test_upsert_preserves_other_lines_and_comments(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / ".env"
            p.write_text("# 禅道\nA=1\nB=old\n", encoding="utf-8")
            r.upsert_env_file(p, {"B": "new #2", "C": "3"})
            content = p.read_text(encoding="utf-8")
            self.assertIn("# 禅道", content)
            self.assertEqual(r.parse_env(content), {"A": "1", "B": "new #2", "C": "3"})
            self.assertIn('B="new #2"', content)       # 含空格/# 的值加引号
            self.assertNotIn('"3"', content)            # 普通值不加引号
            if os.name != "nt":
                self.assertEqual(oct(p.stat().st_mode & 0o777), "0o600")


class RulesTests(unittest.TestCase):
    def test_rules_from_config_json_only(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            self.assertEqual(r.select(proj, "1", "any")["mode"], "worktree")   # 无规则文件 = 默认 worktree
            rule = {"name": "订单", "match": {"bug_id": "1"}, "workspace": str(proj), "target_branch": "main"}
            r.save(r.rules_path(proj), {"rules": [rule]})
            self.assertEqual(r.select(proj, "1", "any")["mode"], "inplace")
            # 旧 routes.json 即使存在也不读：规则只来自 config.json
            r.save(r.legacy_config_path(proj), {"config": {"AUTO_PR": "on"}, "rules": [
                {"name": "x", "match": {"bug_id": "2"}, "workspace": str(proj), "target_branch": "main"}]})
            self.assertEqual(r.select(proj, "2", "any")["mode"], "worktree")
            self.assertEqual(r.load_env(proj), {})
            self.assertIn("routes.json", r.legacy_hint(proj))

    def test_config_json_rejects_config_object_and_bad_rules(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            path = r.rules_path(proj)
            for doc in ({"config": {"A": "1"}, "rules": []}, {"rules": {}}, {"unknown": 1}, [1]):
                r.save(path, doc)
                with self.assertRaises(r.RouteError, msg=str(doc)):
                    r.select(proj, "1", "any")
            r.save(path, {"rules": [{"name": "x", "match": {"regex": "a"}, "workspace": "/w", "target_branch": "b"}]})
            with self.assertRaises(r.RouteError):
                r.select(proj, "1", "any")


class ConfigStatusTests(unittest.TestCase):
    def run_status(self, project):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = bf.cmd_config_status(SimpleNamespace(project=str(project)))
        return code, json.loads(out.getvalue())

    def test_missing_env_reports_missing_and_gitignore_guard(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            code, data = self.run_status(proj)
            self.assertEqual(code, 2)
            self.assertEqual(sorted(data["missing"]), sorted(bf.REQUIRED_KEYS))
            self.assertEqual(Path(data["env_path"]), r.env_path(proj))
            self.assertEqual(Path(data["rules_path"]), r.rules_path(proj))
            self.assertEqual(sorted(data["gitignore_added"]), sorted(r.REQUIRED_IGNORES))
            self.assertIsNone(data["legacy_routes_json"])
            # 再次执行不重复追加
            _, data2 = self.run_status(proj)
            self.assertEqual(data2["gitignore_added"], [])
            self.assertEqual((proj / ".gitignore").read_text(encoding="utf-8").count(".agents/out/"), 1)

    def test_legacy_routes_json_is_hinted_not_read(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            r.save(r.legacy_config_path(proj), {"config": {"ZENTAO_BASE_URL": "http://z", "ZENTAO_ACCOUNT": "a",
                                                             "ZENTAO_PASSWORD": "p"}, "rules": []})
            code, data = self.run_status(proj)
            self.assertEqual(code, 2)                              # 硬切换：旧文件不提供配置
            self.assertEqual(Path(data["legacy_routes_json"]), r.legacy_config_path(proj))
            self.assertIn("迁移", data["hint"])
            self.assertEqual(sorted(data["missing"]), sorted(bf.REQUIRED_KEYS))

    def test_save_config_upserts_env_only(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            args = SimpleNamespace(project=str(proj), pairs=["ZENTAO_BASE_URL=https://z.test", "ZENTAO_ACCOUNT=u",
                                                             "ZENTAO_PASSWORD=p w", "AUTO_PR=on", "BOGUS=1"])
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(bf.cmd_save_config(args), 2)      # 未知键拒绝
            args.pairs = args.pairs[:-1]
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(bf.cmd_save_config(args), 0)
            self.assertEqual(r.load_env(proj)["ZENTAO_PASSWORD"], "p w")
            self.assertFalse(r.rules_path(proj).exists())           # save-config 不碰规则文件
            code, data = self.run_status(proj)
            self.assertEqual(code, 0)
            self.assertEqual(data["missing"], [])


if __name__ == "__main__":
    unittest.main()
