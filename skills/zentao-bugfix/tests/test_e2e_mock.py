"""Mock 全链路端到端验证：mock 禅道 HTTP + 本地 bare 远端 + 假 PR 命令 + 替身 Agent + dws 替身。

不联网、不启动真实 Agent。覆盖：单 Bug 绑定/worktree、批量（绑定组/worktree 组/report 组/冲突/失败路径）、
自动入口 poll-once / fix-from-message、create-pr、新配置位置与 .gitignore 守卫。
运行：PYTHONUTF8=1 python -m unittest tests.test_e2e_mock -v
"""
import datetime
import importlib.util
import json
import os
from pathlib import Path
import unittest

from tests import e2e_mock_infra as infra
from tests.e2e_mock_infra import Fixture, MockZentao, git, kv, make_bug

_spec = importlib.util.spec_from_file_location("e2e_routes", infra.SKILL_DIR / "scripts" / "bugfix_routes.py")
r = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(r)

PR_CMD = "python %s {head} {base}" % str(infra.PR_STUB).replace("\\", "/")
STUB_CMD = "python %s {model} {prompt_file}" % str(infra.STUB_AGENT).replace("\\", "/")
DATE = datetime.date.today().strftime("%Y%m%d")


class Base(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.cleanup)
        self.mock = MockZentao({})
        self.mock.__enter__()
        self.addCleanup(self.mock.__exit__, None, None, None)
        self.fx.base_env(self.mock.base_url, AUTO_PR_CMD=PR_CMD)

    def prepare(self, bug):
        code, out, err = self.fx.cli(["prepare", bug])
        self.assertEqual(code, 0, err + out)
        data = kv(out)
        self.assertIn("OK", out.splitlines())
        return data

    def run_inplace(self, bug):
        d = self.prepare(bug)
        self.assertEqual(d["MODE"], "inplace", d)
        self.fx.stub(d["WORKTREE"], d["REPORT_DIR"], "inplace", bug)
        rec = r.load_record(self.fx.repo, bug)
        self.assertEqual(rec["status"], "committed", rec)
        return d, rec

    def record(self, bug):
        return r.load_record(self.fx.repo, bug)


class TestSingleBug(Base):
    def test_s1_inplace_fix_finish_and_pr(self):
        self.mock.bugs["301"] = make_bug("Order create fail", steps='<p>点击保存报错</p><img src="/file-read-100.png">',
                                         comments=[{"actor": {"realname": "QA"}, "action": "bugcomment", "date": "2026-12-01 10:00:00",
                                                    'comment': '<p>附截图</p><img src="/file-read-100.png">'}])
        self.fx.write_rules(self.fx.order_rule(auto_pr=True))
        d, rec = self.run_inplace("301")
        # 配置位置与守卫
        self.assertTrue(self.fx.env_file().is_file())
        self.assertTrue((self.fx.repo / ".agents" / "runtime" / ".config" / "zentao-bugfix" / "config.json").is_file())
        ignore = (self.fx.repo / ".gitignore").read_text(encoding="utf-8")
        for entry in r.REQUIRED_IGNORES:
            self.assertIn(entry, ignore)
        self.assertEqual(d.get("GITIGNORE_ADDED", "").count(","), 3)          # 首次补 4 项
        # 资料与截图经 mock 禅道拉取
        self.assertTrue((Path(d["REPORT_DIR"]) / "file-read-100.png").is_file())
        self.assertIn("附截图", (Path(d["REPORT_DIR"]) / "bug.md").read_text(encoding="utf-8"))
        self.assertIn("修复 Bug #301 Order create fail", git(self.fx.dev, "log", "-1", "--format=%s"))
        self.assertIn("fixed by stub 301", (self.fx.dev / "a.txt").read_text(encoding="utf-8"))
        for name in ("analysis", "solution", "fix-report"):
            self.assertNotIn("（待填写", (Path(d["REPORT_DIR"]) / (name + ".md")).read_text(encoding="utf-8"))
            self.assertTrue((Path(d["REPORT_DIR"]) / (name + ".html")).is_file())
        code, out, err = self.fx.cli(["create-pr", "301"])
        self.assertEqual(code, 0, err + out)
        self.assertIn("PR_STATUS=created", out)
        self.assertIn("feature/order", self.fx.bare_branches())
        self.assertIn("## Pull Request", (Path(d["REPORT_DIR"]) / "fix-report.md").read_text(encoding="utf-8"))
        self.assertEqual(self.record("301")["pr"]["url"], "https://pr.mock/owner/repo/pull/7")
        code2, out2, _ = self.fx.cli(["config-status"])
        self.assertEqual(code2, 0)
        self.assertEqual(json.loads(out2)["gitignore_added"], [])                # 二次不重复追加

    def test_s2_worktree_fix_uncommitted_then_pr(self):
        self.mock.bugs["302"] = make_bug("Login bug")
        r.upsert_env(self.fx.repo, {"AUTO_PR": "on"})
        d = self.prepare("302")
        self.assertEqual(d["MODE"], "worktree", d)
        wt = Path(d["WORKTREE"])
        self.assertEqual(wt.name, "bugfix_302_%s" % DATE)
        self.assertEqual(d.get("SYNCED"), "yes")                                  # bare 远程 main 已合并
        self.assertEqual(d["INIT_STATUS"], "degraded")                          # mock zip 无 skill → 降级不阻断
        self.assertNotIn("INIT_ERRORS", d)                                        # 提示词目录走本地缓存，未联网
        self.fx.stub(wt, d["REPORT_DIR"], "worktree", "302")
        self.assertEqual(self.record("302")["status"], "prepared")
        self.assertIn("fixed by stub 302", (wt / "a.txt").read_text(encoding="utf-8"))
        self.assertEqual(git(wt, "status", "--porcelain").count("a.txt"), 1)     # 未提交
        code, out, err = self.fx.cli(["create-pr", "302"])
        self.assertEqual(code, 0, err + out)
        self.assertIn("PR_STATUS=created", out)
        self.assertTrue(any(b.startswith("bugfix/302_") for b in self.fx.bare_branches()))
        self.assertIn("修复 Bug #302", git(wt, "log", "-1", "--format=%s"))
        # 主工作空间不受影响
        self.assertEqual(git(self.fx.repo, "status", "--porcelain", "a.txt", "b.txt"), "")


class TestBatch(Base):
    def triage_plan(self, bugs, groups):
        for bug_id, bug in bugs.items():
            self.mock.bugs[bug_id] = bug
        code, out, err = self.fx.cli(["batch", "triage", *bugs])
        self.assertEqual(code, 0, err + out)
        batch_id = kv(out)["BATCH_ID"]
        self.assertEqual(kv(out)["BUG_%s" % next(iter(bugs))].split("|")[0], "triaged")
        proposal = self.fx.tmp / "groups.json"
        proposal.write_text(json.dumps({"groups": groups}, ensure_ascii=False), encoding="utf-8")
        code, out, err = self.fx.cli(["batch", "plan", batch_id, "--groups", str(proposal)])
        self.assertEqual(code, 0, err + out)
        self.assertEqual(kv(out)["PLAN"], str(self.fx.repo / ".agents" / "out" / batch_id[:8] / "zentao-bugfix" / "batches" / batch_id / "plan.md"))
        prompts = sorted(k for k in kv(out) if k.startswith("PROMPT_G"))
        self.assertGreaterEqual(len(prompts), len(groups))
        for key in prompts:
            self.assertTrue(Path(kv(out)[key]).is_file(), kv(out)[key])
        return batch_id, out

    def test_s3_batch_binding_worktree_report_groups(self):
        self.fx.write_rules(self.fx.order_rule(auto_pr=False))
        bugs = {"303": make_bug("Order A"), "304": make_bug("Order B"), "305": make_bug("Login 1"),
                "306": make_bug("Login 2"), "307": make_bug("Config issue")}
        batch_id, out = self.triage_plan(bugs, [
            {"name": "登录", "bugs": ["305", "306"], "files": ["a.txt"], "reason": "同模块"},
            {"name": "配置", "bugs": ["307"], "code_change": False, "reason": "配置问题"}])
        self.assertIn("G01|inplace|#303 #304", out)
        self.assertIn("G02|worktree|#305 #306", out)
        self.assertIn("G03|report|#307", out)
        # 绑定组：逐个 prepare → 替身 → finish
        for bug in ("303", "304"):
            d, rec = self.run_inplace(bug)
            self.assertEqual(rec["commit"], git(self.fx.dev, "rev-parse", "HEAD") if bug == "304" else rec["commit"])
        self.assertEqual(git(self.fx.dev, "rev-list", "--count", "HEAD"), "3")   # 初始 + 2 个独立提交
        # worktree 组：一个 worktree，组内顺序提交；重复 prepare-group 返回 4
        code, out, err = self.fx.cli(["batch", "prepare-group", batch_id, "02"])
        self.assertEqual(code, 0, err + out)
        g = kv(out)
        self.assertEqual(g["MODE"], "group")
        wt = Path(g["WORKSPACE"])
        self.assertEqual(wt.name, "bugfix_batch-%s-g02_%s" % (batch_id.split("-")[1], DATE))
        code, out2, _ = self.fx.cli(["batch", "prepare-group", batch_id, "02"])
        self.assertEqual(code, 4)
        self.assertIn("EXISTS", out2)
        self.fx.stub(wt, g["REPORT_DIR_305"], "group", "305")
        self.fx.stub(wt, g["REPORT_DIR_306"], "group", "306")
        self.assertEqual(self.record("305")["status"], "committed")
        self.assertEqual(git(wt, "rev-parse", "HEAD^"), self.record("305")["commit"])
        self.assertEqual(self.record("306")["commit"], git(wt, "rev-parse", "HEAD"))
        code, out, err = self.fx.cli(["batch", "finish-group", batch_id, "02"])
        self.assertEqual(code, 0, err + out)
        self.assertEqual(kv(out)["STATUS"], "done")
        # report 组：只出报告
        code, out, err = self.fx.cli(["batch", "prepare-group", batch_id, "03"])
        self.assertEqual(code, 0, err + out)
        g3 = kv(out)
        self.assertEqual(g3["MODE"], "report")
        self.fx.stub(self.fx.repo, g3["REPORT_DIR_307"], "report", "307")
        self.assertEqual(len(self.fx.worktrees()), 1)                            # report 组不建 worktree
        code, out, err = self.fx.cli(["batch", "finish-group", batch_id, "03"])
        self.assertEqual(code, 0, err + out)
        code, out, err = self.fx.cli(["batch", "finish-group", batch_id, "01"])
        self.assertEqual(code, 0, err + out)
        code, out, err = self.fx.cli(["batch", "status", batch_id])
        self.assertEqual(code, 0, err + out)
        self.assertEqual(kv(out)["BATCH_STATUS"], "done")
        code, out, err = self.fx.cli(["batch", "check-merge", batch_id])
        self.assertEqual(code, 0, err + out)
        self.assertIn("MERGE_CHECK=clean", out)
        self.assertIn("POST /api.php/v1/tokens", " ".join("%s %s" % x for x in self.mock.requests))

    def test_s4_overlap_detected_by_check_merge(self):
        bugs = {"401": make_bug("Export A"), "402": make_bug("Export B")}
        batch_id, out = self.triage_plan(bugs, [{"name": "A", "bugs": ["401"], "files": ["a.txt"]},
                                                {"name": "B", "bugs": ["402"], "files": ["b.txt"]}])
        for no, bug in (("01", "401"), ("02", "402")):
            code, out, err = self.fx.cli(["batch", "prepare-group", batch_id, no])
            self.assertEqual(code, 0, err + out)
            g = kv(out)
            self.fx.stub(Path(g["WORKSPACE"]), g["REPORT_DIR_%s" % bug], "group", bug, {"STUB_FILE": "a.txt"})
            code, out, err = self.fx.cli(["batch", "finish-group", batch_id, no])
            self.assertEqual(code, 0, err + out)
        code, out, err = self.fx.cli(["batch", "check-merge", batch_id])
        self.assertEqual(code, 1)
        self.assertIn("MERGE_CHECK=conflict", out)
        self.assertIn("CONFLICT=G01+G02|a.txt", out)
        result = json.loads(out[out.index("{"):])
        self.assertEqual(result["conflicts"][0]["files"], ["a.txt"])

    def test_s7_failure_paths(self):
        self.fx.write_rules(self.fx.order_rule(auto_pr=False))
        bugs = {"600": make_bug("Broken", fail=True), "601": make_bug("Order busy"), "602": make_bug("Login dup")}
        for bug_id, bug in bugs.items():
            self.mock.bugs[bug_id] = bug
        code, out, err = self.fx.cli(["batch", "triage", "600", "601", "602"])
        self.assertEqual(code, 0, err + out)
        self.assertTrue(kv(out)["BUG_600"].startswith("fetch_failed"))
        self.assertTrue(kv(out)["BUG_601"].startswith("triaged"))
        self.assertTrue(kv(out)["BUG_602"].startswith("triaged"))
        # 绑定工作区被其他运行占用 → prepare 返回 6 并等待
        token, locks = r.reserve(self.fx.repo, "999", {"workspace": str(self.fx.dev), "branch": "feature/order"})
        try:
            code, out, err = self.fx.cli(["prepare", "601"])
            self.assertEqual(code, 6, out + err)
            self.assertIn("WAITING=", out)
            self.assertIsNone(self.record("601"))                                  # 等待不写运行记录
        finally:
            r.release({"locks": locks, "run_id": token})
        # 释放后恢复：--reuse 继续
        code, out, err = self.fx.cli(["prepare", "601", "--reuse"])
        self.assertEqual(code, 0, err + out)
        # 重复 prepare → 4
        code, out, err = self.fx.cli(["prepare", "601"])
        self.assertEqual(code, 4)
        # 根因待确认分支：替身写待确认报告，不 ready/finish，记录仍 prepared
        d = kv(out) if code == 0 else None
        rec = self.record("601")
        self.fx.stub(self.fx.dev, rec["report_dir"], "inplace", "601", {"STUB_MODE": "awaiting_evidence"})
        rec = self.record("601")
        self.assertEqual(rec["status"], "prepared")
        analysis = (Path(rec["report_dir"]) / "analysis.md").read_text(encoding="utf-8")
        self.assertIn("**结论**: 待确认", analysis)
        self.assertIn("**排查状态**: 等待用户补充", analysis)
        self.assertTrue((Path(rec["report_dir"]) / "fix-report.html").is_file())


class TestAutoEntry(Base):
    def listener_env(self, **extra):
        self.fx.write_env({"ZENTAO_BASE_URL": self.mock.base_url, "ZENTAO_ACCOUNT": "tester", "ZENTAO_PASSWORD": "secret",
                           "TARGET_PROJECT_PATH": str(self.fx.repo), "AGENT_TYPE": "custom", "AGENT_CUSTOM_CMD": STUB_CMD,
                           **extra}, project=self.fx.listener)

    def test_s5_poll_once_serial_with_stub_agent(self):
        self.fx.write_rules(self.fx.order_rule(auto_pr=False))
        self.mock.bugs.update({
            "501": make_bug("Login p1"), "502": make_bug("Login p2"),
            "503": make_bug("Order p3"), "504": make_bug("Done one", resolution="fixed")})
        self.listener_env()
        code, out, err = self.fx.listen(["poll-once", "--limit", "100"])
        self.assertEqual(code, 0, err + out[-2000:])
        summary = json.loads(out[out.index("{"):])
        self.assertEqual(sorted(e["id"] for e in summary["triggered"]), ["501", "502", "503"])
        self.assertEqual(summary["checked"], 4)
        self.assertEqual(summary["pending"], 3)                                  # 有解决方案的 504 在列表阶段即过滤
        self.assertEqual(summary["skipped"], [])
        self.assertEqual(summary["failed"], [])
        self.assertEqual(self.record("503")["status"], "committed")
        self.assertEqual(self.record("501")["mode"], "worktree")
        self.assertEqual(self.record("504"), None)                               # 有解决方案：不建工作区
        self.assertNotIn("notification", summary["triggered"][0])                  # 汇总不含通知明细，通知状态看发件箱
        self.assertEqual(sorted(self.fx.worktrees()), ["bugfix_501_%s" % DATE, "bugfix_502_%s" % DATE])
        # 监听器把 ZENTAO_* 同步到目标 .env 并补 .gitignore
        self.assertIn("ZENTAO_PASSWORD=secret", self.fx.env_file().read_text(encoding="utf-8"))
        self.assertIn(".agents/runtime/.env", (self.fx.repo / ".gitignore").read_text(encoding="utf-8"))
        logs = self.fx.listener / ".agents" / "out" / DATE / "zentao-bugfix" / "logs"
        self.assertTrue((logs / "fix-503.log").is_file())
        sent = json.loads((self.fx.listener / ".agents" / "runtime" / "result-notifications.json").read_text(encoding="utf-8"))
        self.assertTrue(sent and all(v.get("sent") for v in sent.values()))

    def test_s6_fix_from_message(self):
        self.fx.write_rules(self.fx.order_rule(auto_pr=False))
        self.mock.bugs["505"] = make_bug("Order msg")
        self.listener_env()
        code, out, err = self.fx.listen(["fix-from-message", "今天天气不错，散会"])
        self.assertEqual(code, 0, err + out)
        self.assertFalse(json.loads(out[out.index("{"):])["triggered"])
        code, out, err = self.fx.listen(["fix-from-message", "帮忙修一下禅道 bug 505"])
        self.assertEqual(code, 0, err + out[-2000:])
        result = json.loads(out[out.index("{"):])
        self.assertTrue(result["triggered"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "committed")
        self.assertEqual(self.record("505")["status"], "committed")


if __name__ == "__main__":
    unittest.main()
