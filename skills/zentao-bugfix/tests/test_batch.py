"""多 Bug 批量模式：分诊、分组约束、组 worktree、组内逐 Bug 提交、合并冲突检查。

真实临时 Git 仓库，不联网、不启动 Agent；worktree 环境初始化与禅道拉取用替身。
"""
import contextlib
import datetime
import importlib.util
import io
import json
from pathlib import Path
import re
import shlex
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("batch_bugfix", SCRIPTS / "bugfix.py")
bf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bf)
r = bf._routes
# 与 bugfix.py 共用同一个 bugfix_batch 模块实例（patch 才对 cmd_batch 生效）。
bx = bf._batch_module()

INIT_RESULT = {"status": "ok", "skills": ["stub"], "prompt_files": 0, "skills_failed": [],
               "prompt_failed": [], "errors": []}


def git(repo, *args):
    return r.text(repo, *args)


class BatchFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        # 分流项目本身是 Git 仓库：未命中规则的 Bug 从这里建组 worktree（仓库同级目录）。
        self.project = base / "repo"
        self.project.mkdir()
        git(self.project, "init", "-b", "main")
        git(self.project, "config", "user.name", "Test")
        git(self.project, "config", "user.email", "test@example.test")
        for name in ("one.txt", "two.txt"):
            (self.project / name).write_text("initial\n", encoding="utf-8")
        git(self.project, "add", ".")
        git(self.project, "commit", "-m", "initial")
        # 绑定工作区：标题含 Order 的 Bug 原地串行修复。
        self.dev = base / "dev"
        self.dev.mkdir()
        git(self.dev, "init", "-b", "feature/order")
        git(self.dev, "config", "user.name", "Test")
        git(self.dev, "config", "user.email", "test@example.test")
        (self.dev / "dev.txt").write_text("initial\n", encoding="utf-8")
        git(self.dev, "add", ".")
        git(self.dev, "commit", "-m", "initial")
        r.save(r.rules_path(self.project), {"rules": [
            {"name": "订单", "match": {"title_contains": "Order"},
             "workspace": str(self.dev), "target_branch": "feature/order"}]})
        self.now = datetime.datetime(2026, 12, 2, 18, 30, 0)
        self.patchers = [patch.object(bf, "init_worktree_env", return_value=dict(INIT_RESULT))]
        for p in self.patchers:
            p.start()
            self.addCleanup(p.stop)

    def cache(self, bug, title):
        cache = self.project / ".agents" / "out" / "20261202" / "zentao-bugfix" / "bugfix-work" / bug
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "bug.md").write_text("# Bug\n- **标题**: %s\n- **Bug 链接**: https://zentao.test/bug-view-%s.html" % (title, bug), encoding="utf-8")
        return str(cache)

    def fetch(self, titles, fail=(), resolved=()):
        def _fetch(project, bug_id, *a, **kw):
            if bug_id in fail:
                raise SystemExit(3)
            if bug_id in resolved:
                raise bf.ResolutionStop("set")
            title = titles[bug_id]
            return ({"id": bug_id, "title": title}, [], [], self.cache(bug_id, title), "https://zentao.test", "bug")
        return _fetch

    def run_cmd(self, **kw):
        kw.setdefault("project", str(self.project))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return bf.cmd_batch(SimpleNamespace(**kw))

    def triage(self, titles, fail=(), resolved=()):
        ids = [str(b) for b in titles] + [str(b) for b in fail] + [str(b) for b in resolved]
        with patch.object(bf, "fetch_bug_full", side_effect=self.fetch(titles, fail, resolved)), \
             patch.object(bx, "new_batch_id", return_value="20261202-183000"):
            code = self.run_cmd(batch_cmd="triage", bug_ids=ids)
        self.assertEqual(code, 0)
        return bx.load_batch(self.project, "20261202-183000")

    def proposal(self, path, groups, files_by_bug=None):
        data = {"groups": groups}
        if files_by_bug:
            data["files_by_bug"] = files_by_bug
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def docs(self, bug):
        rec = r.load_record(self.project, bug)
        for name in ("analysis.md", "solution.md", "fix-report.md"):
            (Path(rec["report_dir"]) / name).write_text("完整的分析、方案或验证记录", encoding="utf-8")

    @property
    def check(self):
        return shlex.quote(sys.executable) + ' -c "print(123)"'


class TriageTests(BatchFixture):
    def test_batch_id_and_paths(self):
        self.assertEqual(bx.new_batch_id(self.now), "20261202-183000")
        self.assertEqual(bx.batch_path(self.project, "20261202-183000"),
                         r.root(self.project) / "batches" / "20261202-183000.json")
        self.assertEqual(bx.out_dir_for(self.project, "20261202-183000"),
                         self.project.resolve() / ".agents" / "out" / "20261202" / "zentao-bugfix" / "batches" / "20261202-183000")

    def test_triage_records_route_resolution_and_failures(self):
        batch = self.triage({"1": "ORDER fail", "2": "Login bug", "3": "Export bug"}, fail={"9"}, resolved={"8"})
        by_id = {b["bug_id"]: b for b in batch["bugs"]}
        self.assertEqual(by_id["1"]["route"]["mode"], "inplace")
        self.assertEqual(by_id["1"]["route"]["branch"], "feature/order")
        self.assertEqual(by_id["2"]["route"]["mode"], "worktree")
        self.assertEqual(by_id["1"]["status"], "triaged")
        self.assertEqual(by_id["8"]["status"], "skipped_resolved")
        self.assertEqual(by_id["9"]["status"], "fetch_failed")
        self.assertEqual(batch["status"], "triaged")
        triage_md = bx.out_dir_for(self.project, batch["batch_id"]) / "triage.md"
        self.assertTrue(triage_md.is_file())
        self.assertIn("#8", triage_md.read_text(encoding="utf-8"))

    def test_triage_rejects_non_numeric_and_missing(self):
        with self.assertRaises(SystemExit):
            self.run_cmd(batch_cmd="triage", bug_ids=["abc"])
        self.assertEqual(self.run_cmd(batch_cmd="triage", bug_ids=[]), 2)


class GroupingTests(unittest.TestCase):
    def bug(self, bug_id, mode="worktree", status="triaged", branch="main", workspace="P"):
        route = {"mode": mode, "branch": branch, "workspace": workspace, "reason": "x", "auto_pr": None}
        return {"bug_id": bug_id, "title": "t" + bug_id, "status": status, "route": route}

    def test_inplace_bugs_auto_group_by_target(self):
        batch = {"batch_id": "b", "bugs": [self.bug("1", "inplace", branch="f1"), self.bug("2", "inplace", branch="f1"),
                                            self.bug("3", "inplace", workspace="Q", branch="f1"), self.bug("4")]}
        groups, warnings = bx.build_groups(batch, {"groups": [{"name": "solo", "bugs": ["4"]}]})
        self.assertEqual([g["kind"] for g in groups], ["inplace", "inplace", "worktree"])
        self.assertEqual(sorted(groups[0]["bugs"]), ["1", "2"])
        self.assertEqual(groups[1]["bugs"], ["3"])
        self.assertEqual(groups[2]["bugs"], ["4"])
        self.assertEqual(warnings, [])

    def test_proposal_must_cover_pool_exactly(self):
        batch = {"batch_id": "b", "bugs": [self.bug("1"), self.bug("2"), self.bug("3", "inplace")]}
        with self.assertRaisesRegex(bx.BatchError, "2"):
            bx.build_groups(batch, {"groups": [{"name": "a", "bugs": ["1"]}]})          # 漏掉 2
        with self.assertRaisesRegex(bx.BatchError, "7"):
            bx.build_groups(batch, {"groups": [{"name": "a", "bugs": ["1", "2", "7"]}]})  # 未知 Bug
        with self.assertRaisesRegex(bx.BatchError, "3"):
            bx.build_groups(batch, {"groups": [{"name": "a", "bugs": ["1", "2", "3"]}]})  # 绑定 Bug 不可入 worktree 组

    def test_cross_group_file_overlap_rejected(self):
        batch = {"batch_id": "b", "bugs": [self.bug("1"), self.bug("2")]}
        proposal = {"groups": [{"name": "a", "bugs": ["1"], "files": ["src/a.py", "src/b.py"]},
                               {"name": "b", "bugs": ["2"], "files": ["src/b.py"]}]}
        with self.assertRaisesRegex(bx.BatchError, "src/b.py"):
            bx.build_groups(batch, proposal)

    def test_report_group_exempt_and_inplace_overlap_only_warns(self):
        batch = {"batch_id": "b", "bugs": [self.bug("1"), self.bug("2"), self.bug("3", "inplace")]}
        proposal = {"groups": [{"name": "a", "bugs": ["1"], "files": ["src/a.py"]},
                               {"name": "doc", "bugs": ["2"], "files": ["src/a.py"], "code_change": False}],
                    "files_by_bug": {"3": ["src/a.py"]}}
        groups, warnings = bx.build_groups(batch, proposal)
        self.assertEqual(groups[-1]["kind"], "report")
        self.assertEqual(len(warnings), 1)
        self.assertIn("src/a.py", warnings[0])

    def test_group_limit_and_bad_paths(self):
        batch = {"batch_id": "b", "bugs": [self.bug(str(i)) for i in range(1, 7)]}
        with self.assertRaisesRegex(bx.BatchError, "5"):
            bx.build_groups(batch, None)
        with self.assertRaisesRegex(bx.BatchError, r"\.\."):
            bx.build_groups({"batch_id": "b", "bugs": [self.bug("1")]},
                            {"groups": [{"name": "a", "bugs": ["1"], "files": ["../x.py"]}]})

    def test_default_one_group_per_bug_when_no_proposal(self):
        batch = {"batch_id": "b", "bugs": [self.bug("1"), self.bug("2")]}
        groups, warnings = bx.build_groups(batch, None)
        self.assertEqual([g["bugs"] for g in groups], [["1"], ["2"]])
        self.assertEqual(groups[0]["name"], "Bug #1")


class PlanTests(BatchFixture):
    def test_plan_writes_handoff_and_prompt_per_group(self):
        self.triage({"1": "ORDER fail", "2": "Login bug", "3": "Login bug 2", "4": "Doc bug"})
        path = self.project / "groups.json"
        prop = self.proposal(path, [{"name": "登录", "bugs": ["2", "3"], "files": ["login.py"], "reason": "同模块"},
                                    {"name": "文档", "bugs": ["4"], "code_change": False, "reason": "配置问题"}])
        self.assertEqual(self.run_cmd(batch_cmd="plan", batch_id="20261202-183000", groups=prop, max_groups=5), 0)
        batch = bx.load_batch(self.project, "20261202-183000")
        self.assertEqual(batch["status"], "planned")
        self.assertEqual([g["kind"] for g in batch["groups"]], ["inplace", "worktree", "report"])
        out = bx.out_dir_for(self.project, "20261202-183000")
        plan = (out / "plan.md").read_text(encoding="utf-8")
        self.assertIn("G01", plan)
        self.assertIn("#1", plan)
        handoff = (out / "handoff-group-02.md").read_text(encoding="utf-8")
        self.assertIn("login.py", handoff)
        self.assertIn("#2", handoff)
        prompt = (out / "prompt-group-02.md").read_text(encoding="utf-8")
        self.assertIn(str(out / "handoff-group-02.md"), prompt)
        self.assertIn("prepare-group", prompt)
        self.assertTrue((out / "prompt-group-01.md").is_file())

    def test_plan_rejects_invalid_proposal_and_keeps_status(self):
        self.triage({"1": "Login bug", "2": "Export bug"})
        path = self.project / "groups.json"
        prop = self.proposal(path, [{"name": "a", "bugs": ["1"], "files": ["x.py"]},
                                    {"name": "b", "bugs": ["2"], "files": ["x.py"]}])
        self.assertEqual(self.run_cmd(batch_cmd="plan", batch_id="20261202-183000", groups=prop, max_groups=5), 2)
        self.assertEqual(bx.load_batch(self.project, "20261202-183000")["status"], "triaged")


class GroupExecutionTests(BatchFixture):
    def prepare_two_groups(self):
        self.triage({"1": "Login bug", "2": "Export bug"})
        path = self.project / "groups.json"
        prop = self.proposal(path, [{"name": "登录", "bugs": ["1"], "files": ["one.txt"]},
                                    {"name": "导出", "bugs": ["2"], "files": ["two.txt"]}])
        self.assertEqual(self.run_cmd(batch_cmd="plan", batch_id="20261202-183000", groups=prop, max_groups=5), 0)
        for group in ("01", "02"):
            with patch.object(bf, "fetch_bug_full", side_effect=self.fetch({"1": "Login bug", "2": "Export bug"})):
                self.assertEqual(self.run_cmd(batch_cmd="prepare-group", batch_id="20261202-183000", group=group,
                                              reuse=False, base_branch=None, force=False), 0)
        return bx.load_batch(self.project, "20261202-183000")

    def test_prepare_group_creates_one_worktree_with_per_bug_records(self):
        batch = self.prepare_two_groups()
        g1, g2 = batch["groups"]
        self.assertEqual(g1["status"], "prepared")
        self.assertEqual(g2["status"], "prepared")
        self.assertEqual(g1["branch"], "bugfix/batch-183000-g01_" + datetime.date.today().strftime("%Y%m%d"))
        self.assertEqual(Path(g1["workspace"]).name, g1["branch"].replace("/", "_"))
        self.assertNotEqual(g1["workspace"], g2["workspace"])
        rec = r.load_record(self.project, "1")
        self.assertEqual(rec["mode"], "group")
        self.assertEqual(rec["route"]["workspace"], g1["workspace"])
        self.assertEqual(rec["route"]["branch"], g1["branch"])
        self.assertEqual(rec["status"], "prepared")
        self.assertTrue((Path(rec["report_dir"]) / "analysis.md").is_file())
        self.assertTrue((Path(rec["report_dir"]) / "solution.md").is_file())
        self.assertEqual(git(g1["workspace"], "branch", "--show-current"), g1["branch"])
        self.assertEqual(git(self.project, "branch", "--show-current"), "main")

    def test_prepare_group_twice_requires_reuse(self):
        self.prepare_two_groups()
        with patch.object(bf, "fetch_bug_full", side_effect=self.fetch({"1": "Login bug", "2": "Export bug"})):
            code = self.run_cmd(batch_cmd="prepare-group", batch_id="20261202-183000", group="01",
                                reuse=False, base_branch=None, force=False)
        self.assertEqual(code, 4)

    def test_group_serial_ready_and_finish_chain_commits(self):
        self.triage({"1": "Login bug", "2": "Export bug"})
        path = self.project / "groups.json"
        prop = self.proposal(path, [{"name": "登录导出", "bugs": ["1", "2"], "files": ["one.txt", "two.txt"]}])
        self.assertEqual(self.run_cmd(batch_cmd="plan", batch_id="20261202-183000", groups=prop, max_groups=5), 0)
        with patch.object(bf, "fetch_bug_full", side_effect=self.fetch({"1": "Login bug", "2": "Export bug"})):
            self.assertEqual(self.run_cmd(batch_cmd="prepare-group", batch_id="20261202-183000", group="01",
                                          reuse=False, base_branch=None, force=False), 0)
        wt = Path(bx.load_batch(self.project, "20261202-183000")["groups"][0]["workspace"])
        base_head = git(wt, "rev-parse", "HEAD")
        # 组内必须顺序：Bug 2 先于 Bug 1 时拒绝
        self.docs("2")
        with self.assertRaisesRegex(r.RouteError, "顺序"):
            r.ready(self.project, "2")
        # ready 前代码必须干净
        self.docs("1")
        (wt / "one.txt").write_text("changed\n", encoding="utf-8")
        with self.assertRaisesRegex(r.RouteError, "代码"):
            r.ready(self.project, "1")
        (wt / "one.txt").write_text("initial\n", encoding="utf-8")
        r.ready(self.project, "1")
        (wt / "one.txt").write_text("fix one\n", encoding="utf-8")
        rec1 = r.finish(self.project, "1", ["one.txt"], self.check)
        self.assertEqual(rec1["status"], "committed")
        self.assertEqual(git(wt, "rev-parse", "HEAD^"), base_head)
        self.assertIn("修复 Bug #1", git(wt, "log", "-1", "--format=%s"))
        # Bug 2：expected HEAD = Bug 1 的提交
        self.docs("2")
        r.ready(self.project, "2")
        (wt / "two.txt").write_text("fix two\n", encoding="utf-8")
        rec2 = r.finish(self.project, "2", ["two.txt"], self.check)
        self.assertEqual(git(wt, "rev-parse", "HEAD^"), rec1["commit"])
        self.assertEqual(rec2["status"], "committed")
        self.assertEqual(len(git(wt, "log", "--format=%s", "main..HEAD").splitlines()), 2)

    def test_finish_group_status_and_merge_check(self):
        batch = self.prepare_two_groups()
        g1, g2 = batch["groups"]
        # 未完成时 finish-group 拒绝
        self.assertEqual(self.run_cmd(batch_cmd="finish-group", batch_id="20261202-183000", group="01", abandon=False), 8)
        # 两组实际都改 one.txt 的不同内容（分组预估偏差）→ 合并冲突
        for group, bug, content in ((g1, "1", "from g1\n"), (g2, "2", "from g2\n")):
            wt = Path(group["workspace"])
            self.docs(bug)
            r.ready(self.project, bug)
            (wt / "one.txt").write_text(content, encoding="utf-8")
            r.finish(self.project, bug, ["one.txt"], self.check)
        self.assertEqual(self.run_cmd(batch_cmd="finish-group", batch_id="20261202-183000", group="01", abandon=False), 0)
        batch = bx.load_batch(self.project, "20261202-183000")
        self.assertEqual(batch["groups"][0]["status"], "done")
        result = bx.check_merge(bf, r, self.project, "20261202-183000")
        self.assertFalse(result["unsupported"])
        self.assertEqual(len(result["conflicts"]), 1)
        self.assertEqual(result["conflicts"][0]["groups"], ["G01", "G02"])
        self.assertIn("one.txt", result["conflicts"][0]["files"])

    def test_report_group_finish_requires_complete_docs(self):
        self.triage({"1": "Config bug"})
        path = self.project / "groups.json"
        prop = self.proposal(path, [{"name": "配置", "bugs": ["1"], "code_change": False, "reason": "预计无需代码修改"}])
        self.assertEqual(self.run_cmd(batch_cmd="plan", batch_id="20261202-183000", groups=prop, max_groups=5), 0)
        with patch.object(bf, "fetch_bug_full", side_effect=self.fetch({"1": "Config bug"})):
            self.assertEqual(self.run_cmd(batch_cmd="prepare-group", batch_id="20261202-183000", group="01",
                                          reuse=False, base_branch=None, force=False), 0)
        batch = bx.load_batch(self.project, "20261202-183000")
        self.assertEqual(batch["groups"][0]["kind"], "report")
        self.assertNotIn("workspace", batch["groups"][0])
        rec = r.load_record(self.project, "1")
        self.assertEqual(rec["mode"], "report")
        self.assertEqual(Path(rec["report_dir"]).resolve(), (self.project / ".agents" / "out" / datetime.date.today().strftime("%Y%m%d") / "zentao-bugfix" / "1").resolve())
        self.assertEqual(sorted(p.name for p in self.project.parent.iterdir()), ["dev", "repo"])  # 未建 worktree
        self.assertEqual(self.run_cmd(batch_cmd="finish-group", batch_id="20261202-183000", group="01", abandon=False), 8)
        self.docs("1")
        self.assertEqual(self.run_cmd(batch_cmd="finish-group", batch_id="20261202-183000", group="01", abandon=False), 0)
        self.assertEqual(bx.load_batch(self.project, "20261202-183000")["groups"][0]["status"], "done")

    def test_status_and_group_pr_dry_run(self):
        # 本地 bare 远程 + 自定义 PR 命令模板：dry-run 不实际推送/创建。
        remote = self.project.parent / "remote.git"
        remote.mkdir()
        git(self.project, "init", "-b", "main", "--bare", str(remote))
        git(self.project, "remote", "add", "origin", str(remote))
        r.save(r.rules_path(self.project), {"rules": [
            {"name": "订单", "match": {"title_contains": "Order"},
             "workspace": str(self.dev), "target_branch": "feature/order"}]})
        r.upsert_env(self.project, {"AUTO_PR_CMD": "dummy-pr {head} {base}"})
        self.prepare_two_groups()
        batch = bx.load_batch(self.project, "20261202-183000")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(bx.cmd_status(SimpleNamespace(project=str(self.project), batch_id="20261202-183000"), bf, r), 0)
        self.assertIn("G01", output.getvalue())
        self.assertIn("prepared", output.getvalue())
        with self.assertRaisesRegex(bx.BatchError, "finish"):
            bx.create_group_pr(bf, r, self.project, "20261202-183000", "01", dry_run=True)
        g1 = batch["groups"][0]
        wt = Path(g1["workspace"])
        self.docs("1")
        r.ready(self.project, "1")
        (wt / "two.txt").write_text("fix\n", encoding="utf-8")
        r.finish(self.project, "1", ["two.txt"], self.check)
        result = bx.create_group_pr(bf, r, self.project, "20261202-183000", "01", force=True, dry_run=True)
        self.assertEqual(result["status"], "dry_run")
        self.assertEqual(result["head"], g1["branch"])
        self.assertIn("#1", result["title"])
        self.assertEqual(self.run_cmd(batch_cmd="create-pr", batch_id="20261202-183000", group="01",
                                      base=None, title=None, force=False, dry_run=False), 8)  # auto_pr 未开启


if __name__ == "__main__":
    unittest.main()
