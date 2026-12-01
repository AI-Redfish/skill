"""Regression tests for the skill-creator-plus scripts (pure standard library unittest).

Covers the gate state machine, review_checklist positives/negatives, env_utils
read/write/gitignore, the environment self-check (ensure_dependency.py) and
gen_test_report with the bundled benchmark / review-page tools.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL_DIR / "scripts"
PY = sys.executable


def child_env(extra: dict | None = None) -> dict:
    """UTF-8 on both sides of the pipe and no stray bytecode (see references/windows-encoding.md)."""
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PI_PROVIDER", None)
    if extra:
        env.update(extra)
    return env


def run_script(name: str, *args: str, env_extra: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(SCRIPTS / name), *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=120, env=child_env(env_extra), cwd=str(tempfile.gettempdir()))


def as_json(proc: subprocess.CompletedProcess) -> dict:
    return json.loads(proc.stdout[proc.stdout.index("{"):])


def write_run(base: Path, passed: bool = True) -> Path:
    """One graded run in the official workspace layout (outputs/ + run-1/grading.json + timing.json)."""
    (base / "outputs").mkdir(parents=True, exist_ok=True)
    (base / "outputs" / "result.txt").write_text("hello\n", encoding="utf-8")
    run = base / "run-1"
    run.mkdir(exist_ok=True)
    (run / "grading.json").write_text(json.dumps({
        "summary": {"pass_rate": 1.0 if passed else 0.0, "passed": 1 if passed else 0, "failed": 0 if passed else 1, "total": 1},
        "expectations": [{"text": "t", "passed": passed, "evidence": "e"}]}), encoding="utf-8")
    (run / "timing.json").write_text(json.dumps({"total_tokens": 1200, "duration_ms": 2000, "total_duration_seconds": 2.0}),
                                     encoding="utf-8")
    return run


class TestSelfCheck(unittest.TestCase):
    """ensure_dependency.py: environment + bundled capabilities, no network."""

    def test_all_bundled_capabilities_present(self):
        proc = run_script("ensure_dependency.py")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = as_json(proc)
        self.assertEqual(data["missing_capabilities"], [])
        self.assertTrue(all(data["capabilities"].values()), data["capabilities"])
        self.assertIn(data["status"], ("ok", "degraded"))
        self.assertTrue(data["python"]["ok"])
        self.assertIn("eval", data["capabilities"])
        self.assertIn("viewer", data["capabilities"])
        self.assertIsInstance(data["pyyaml"], bool)

    def test_json_file_and_hint(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "selfcheck.json"
            proc = run_script("ensure_dependency.py", "--json", str(out))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out.is_file())
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["capabilities"], as_json(proc)["capabilities"])
        self.assertIn("hint", as_json(proc))

    def test_pi_missing_is_reported_not_fatal(self):
        proc = run_script("ensure_dependency.py", env_extra={"PATH": ""})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        data = as_json(proc)
        self.assertFalse(data["pi"]["found"])
        self.assertIn("Pi CLI", data["hint"])

    def test_bad_arguments_exit_2(self):
        proc = run_script("ensure_dependency.py", "--no-such-option")
        self.assertEqual(proc.returncode, 2)


class TestGate(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.ws = Path(self._td.name) / "ws"
        (self.ws / "skill-x").mkdir(parents=True)
        self.checklist = self.ws / "cl.json"

    def tearDown(self):
        self._td.cleanup()

    def _gate(self, *args):
        return run_script("gate.py", *args)

    def test_full_lifecycle_with_guards(self):
        r = self._gate("init", "--skill", str(self.ws / "skill-x"), "--workspace", str(self.ws))
        self.assertEqual(r.returncode, 0)
        # 理解闭环未过：低信心拒绝
        r = self._gate("clarify-pass", "--workspace", str(self.ws), "--confidence", "80")
        self.assertEqual(r.returncode, 2)
        # 理解闭环未过：不得评审（phase=clarify 拒绝 review-pass）
        self.checklist.write_text('{"status":"pass","summary":{"failed":0}}', encoding="utf-8")
        r = self._gate("review-pass", "--workspace", str(self.ws),
                       "--confidence", "96", "--checklist", str(self.checklist))
        self.assertEqual(r.returncode, 2)
        # 理解闭环通过 → 进入编写
        r = self._gate("clarify-pass", "--workspace", str(self.ws), "--confidence", "95",
                       "--notes", "复述：…；关键假设：…")
        self.assertEqual(r.returncode, 0)
        # 低置信度拒绝
        self.checklist.write_text('{"status":"pass","summary":{"failed":0}}', encoding="utf-8")
        r = self._gate("review-pass", "--workspace", str(self.ws),
                       "--confidence", "80", "--checklist", str(self.checklist))
        self.assertEqual(r.returncode, 2)
        # checklist 未通过拒绝
        self.checklist.write_text('{"status":"fail"}', encoding="utf-8")
        r = self._gate("review-pass", "--workspace", str(self.ws),
                       "--confidence", "96", "--checklist", str(self.checklist))
        self.assertEqual(r.returncode, 2)
        # 测试未评审先跑 → 拒绝
        r = self._gate("test-pass", "--workspace", str(self.ws))
        self.assertEqual(r.returncode, 2)
        # 合法评审通过
        self.checklist.write_text('{"status":"pass","summary":{"failed":0,"warned":0}}',
                                  encoding="utf-8")
        r = self._gate("review-pass", "--workspace", str(self.ws),
                       "--confidence", "95", "--checklist", str(self.checklist))
        self.assertEqual(r.returncode, 0)
        # 测试失败 → 退回 writing 且作废评审
        r = self._gate("test-fail", "--workspace", str(self.ws))
        self.assertEqual(r.returncode, 0)
        st = as_json(self._gate("show", "--workspace", str(self.ws)))["state"]
        self.assertEqual(st["phase"], "writing")
        self.assertFalse(st["review"]["passed"])
        # 未经重新评审直接 test-pass → 拒绝
        r = self._gate("test-pass", "--workspace", str(self.ws))
        self.assertEqual(r.returncode, 2)
        # 重评 → 测试过 → 报告缺失文件拒绝 → 补齐后完成
        self._gate("review-pass", "--workspace", str(self.ws),
                   "--confidence", "96", "--checklist", str(self.checklist))
        self._gate("test-pass", "--workspace", str(self.ws))
        r = self._gate("report-done", "--workspace", str(self.ws),
                       "--report", str(self.ws / "nope.md"))
        self.assertEqual(r.returncode, 2)
        report = self.ws / "report.md"
        report.write_text("# 报告", encoding="utf-8")
        r = self._gate("report-done", "--workspace", str(self.ws), "--report", str(report))
        self.assertEqual(r.returncode, 0)
        st = as_json(self._gate("show", "--workspace", str(self.ws)))["state"]
        self.assertEqual(st["phase"], "done")
        self.assertEqual(st["review"]["rounds"], 2)
        self.assertEqual(st["test"]["rounds"], 2)  # 1 轮失败 + 1 轮通过

    def test_requirement_change_reclarify_from_writing(self):
        """需求变更：从 writing 阶段重新走理解闭环（scope-change 路径）。"""
        self._gate("init", "--skill", str(self.ws / "skill-x"), "--workspace", str(self.ws))
        self._gate("clarify-pass", "--workspace", str(self.ws), "--confidence", "95")
        # 用户改需求 → 回到理解闭环 → 重新通过
        r = self._gate("clarify-fail", "--workspace", str(self.ws), "--notes", "新增导出格式")
        self.assertEqual(r.returncode, 0)
        st = as_json(self._gate("show", "--workspace", str(self.ws)))["state"]
        self.assertEqual(st["phase"], "clarify")
        r = self._gate("clarify-pass", "--workspace", str(self.ws), "--confidence", "96")
        self.assertEqual(r.returncode, 0)
        st = as_json(self._gate("show", "--workspace", str(self.ws)))["state"]
        self.assertEqual(st["phase"], "writing")
        self.assertTrue(st["clarify"]["passed"])


GOOD_SKILL_MD = """---
name: demo-skill
description: 演示用 skill。当用户想演示时使用，处理 xxx 文件并输出 yyy。
metadata:
  author: t
  version: "1.0"
---
# demo-skill
## 双闭环流程（最高优先级）
### 第一闭环：理解闭环
回答前先提问，每次只问一个问题，围绕真实目标/背景/约束等追问，
对用户真正想要什么有 95% 信心前只提问澄清，不给最终方案。
### 第二闭环：输出审查闭环
形成答案后不直接输出，先自查再修正再审查，直到 95% 准确性信心。
### 最终输出要求
先一句话复述需求，再给可执行方案，说明关键假设与剩余不确定性。
## 功能说明
做演示。
## 操作步骤
1. 步骤一
## 示例
- 演示一下
## 错误处理
见退出码表。
## 输出精简约束（所有落盘产物与答复通用）
1. **只落盘有用的**：只把用户会直接使用的产物写到磁盘；过程稿、中间草稿、
   重复副本、无人引用的说明文件一律不落盘。
2. **中间产物隔离**：确需保留的中间产物收进专门子目录或 `.agents/` 隐藏目录，
   不与交付产物混放；交付目录顶层只出现用户要的文件。
3. **落盘前自问**：写文件前先问“用户会直接使用它吗”；不会就不写，改为文字说明。
4. **答复同理**：汇报只讲结论、路径、风险与待办，不复述中间过程与脚本日志。
5. **本 skill 针对性约束**：交付物只有 yyy；中间产物放 `.agents/out/YYYYMMDD/demo-skill/`。
## 路径与输出位置约定
- **产物 git 托管指定**：yyy 交付物**需要被 git 管理**，按项目约定落盘；
  运行数据**不需要被 git 管理**，统一输出到 `<工作目录>/.agents/out/YYYYMMDD/demo-skill/`
  （YYYYMMDD 为当天日期；非 git 托管产物目录，由 .gitignore 忽略）；用户明确指定目录时以用户为准。
- **环境信息指定**：键值配置存 `.agents/runtime/.env`，浏览器登录态存
  `.agents/runtime/profiles/demo-skill/chrome`，结构化配置存 `.agents/runtime/.config/demo-skill/`；
  环境信息不入 git、不进 out、不参与清理。
- **out 产物清理**：今日首次执行任务完成后检查一次 `.agents/out/` 下的日期目录；
  目录日期距今天超过 15 天时提示用户可删除，用户确认后才删除，AI 不自行删除；
  只检查日期目录，日期目录之外的持久数据（如浏览器登录态）不清理。
## 自我沉淀闭环（每次对话结束必检）
1. **回顾识别**：每次对话结束前，回顾本次对话是否出现值得沉淀的信号——
   新踩的坑与有效解法、被用户纠正的默认值/流程/输出习惯、可复用的模板与
   脚本能力缺口。
2. **有沉淀候选 → 主动询问用户**（一次只问一个）：
   「本次对话发现 <X>，是否沉淀进本 skill（修改 SKILL.md / references/ / scripts/）？」
3. **用户确认后**：遵循本 skill 自身产出规范小步修改对应文件（不重写整个 skill），
   并递增 frontmatter 的 `metadata.version`；用户拒绝则不强改
4. **无沉淀候选 → 不打扰用户**，正常结束
5. **判定标准**：只沉淀未来场景会复用的通用规律，一次性细节不沉淀
## 不适用场景
- 非演示任务
"""


class TestReviewChecklist(unittest.TestCase):
    def _make(self, root: Path, skill_md: str, script: str | None = None) -> Path:
        sk = root / "demo-skill"
        (sk / "scripts").mkdir(parents=True, exist_ok=True)
        (sk / "SKILL.md").write_text(skill_md, encoding="utf-8")
        if script:
            (sk / "scripts" / "s.py").write_text(script, encoding="utf-8")
        return sk

    def test_good_skill_passes(self):
        with tempfile.TemporaryDirectory() as td:
            sk = self._make(Path(td), GOOD_SKILL_MD,
                            '#!/usr/bin/env python3\n"""doc"""\nimport json\nprint(json.dumps({}))\n')
            r = run_script("review_checklist.py", "--skill", str(sk), "--workdir", td)
            self.assertEqual(r.returncode, 0, r.stdout)

    def test_bad_skill_fails(self):
        with tempfile.TemporaryDirectory() as td:
            # 检测用假密钥拼接书写，避免本文件自身命中密钥扫描
            bad = GOOD_SKILL_MD.replace("name: demo-skill", "name: DemoSkill")
            sk = self._make(Path(td), bad,
                            'import requests\nAPI_KEY = "' + "sk-" + 'abcdefgh12345678"\n')
            out = Path(td) / "cl.json"
            r = run_script("review_checklist.py", "--skill", str(sk), "--workdir", td,
                           "--json", str(out))
            self.assertEqual(r.returncode, 1)
            data = json.loads(out.read_text(encoding="utf-8"))
            ids = {c["id"] for c in data["checks"] if c["status"] == "fail"}
            self.assertIn("frontmatter.name", ids)
            self.assertIn("frontmatter.name_dir_match", ids)
            self.assertIn("scripts.pep723.s.py", ids)
            self.assertIn("security.secrets", ids)

    def test_missing_double_loop_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            # 整段删除双闭环内容（只删标题不够，正文要素仍会被检测到）
            start = GOOD_SKILL_MD.index("## 双闭环流程")
            end = GOOD_SKILL_MD.index("## 功能说明")
            bad = GOOD_SKILL_MD[:start] + GOOD_SKILL_MD[end:]
            sk = self._make(Path(td), bad)
            r = run_script("review_checklist.py", "--skill", str(sk), "--workdir", td)
            self.assertEqual(r.returncode, 1)
            ids = {c["id"] for c in json.loads(
                r.stdout[r.stdout.index("{"):])["checks"] if c["status"] == "fail"}
            self.assertIn("body.loop_understanding", ids)
            self.assertIn("body.loop_output_review", ids)

    def test_missing_output_minimalism_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            # 整段删除输出精简约束章节 → error 级拦截
            start = GOOD_SKILL_MD.index("## 输出精简约束")
            end = GOOD_SKILL_MD.index("## 不适用场景")
            bad = GOOD_SKILL_MD[:start] + GOOD_SKILL_MD[end:]
            sk = self._make(Path(td), bad)
            r = run_script("review_checklist.py", "--skill", str(sk), "--workdir", td)
            self.assertEqual(r.returncode, 1)
            ids = {c["id"] for c in json.loads(
                r.stdout[r.stdout.index("{"):])["checks"] if c["status"] == "fail"}
            self.assertIn("body.output_minimalism", ids)

    def test_dangling_reference_warns(self):
        """正文引用了不存在的文件 → warn（需评审确认）；占位符路径与官方依赖路径不算引用。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            md = GOOD_SKILL_MD.replace(
                "## 功能说明\n做演示。",
                "## 功能说明\n做演示。细则见 [评审指南](references/review.md) 与 `references/missing.md`。\n"
                "模板占位 `references/<topic>.md` 不计。\n"
                "可参考官方 `agents/grader.md`。\n"
                "示例脚本见 `scripts/example.py`。")
            sk = self._make(root, md, 'import json\nprint(json.dumps({}))\n')
            (sk / "references").mkdir()
            (sk / "references" / "review.md").write_text("# x\n", encoding="utf-8")
            out = root / "cl.json"
            r = run_script("review_checklist.py", "--skill", str(sk), "--workdir", td, "--json", str(out))
            self.assertEqual(r.returncode, 0, "warn 级不阻断")
            data = json.loads(out.read_text(encoding="utf-8"))
            check = next(c for c in data["checks"] if c["id"] == "body.references_exist")
            self.assertEqual(check["status"], "warn")
            listed = check["message"].split("：", 1)[1]
            self.assertIn("references/missing.md", listed)
            self.assertIn("scripts/example.py", listed)
            self.assertNotIn("review.md", listed.replace("missing.md", ""), "existing file is not listed")
            self.assertNotIn("<topic>", listed, "placeholder paths are not references")
            self.assertNotIn("agents/grader.md", listed, "paths flagged as 官方 belong to the dependency")
            # 补齐文件后同一 skill 通过该检查
            (sk / "references" / "missing.md").write_text("# x\n", encoding="utf-8")
            (sk / "scripts" / "example.py").write_text("# x\n", encoding="utf-8")
            r = run_script("review_checklist.py", "--skill", str(sk), "--workdir", td, "--json", str(out))
            self.assertEqual(r.returncode, 0, r.stdout)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(next(c for c in data["checks"] if c["id"] == "body.references_exist")["status"], "pass")

    def test_env_inside_skill_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            sk = self._make(Path(td), GOOD_SKILL_MD)
            (sk / ".agents").mkdir()
            (sk / ".agents" / ".env").write_text("A=1\n", encoding="utf-8")
            r = run_script("review_checklist.py", "--skill", str(sk), "--workdir", td)
            self.assertEqual(r.returncode, 1)
            self.assertIn("security.env_location", r.stdout)

    def test_prompt_engineering_warns(self):
        with tempfile.TemporaryDirectory() as td:
            # 去掉不确定性措辞（防幻觉）、不给输出格式约定 → 两条 warn
            # 并把双闭环章节移到末尾（关键指令位置） → 第三条 warn
            start = GOOD_SKILL_MD.index("## 双闭环流程")
            end = GOOD_SKILL_MD.index("## 功能说明")
            loop = GOOD_SKILL_MD[start:end]
            rest = GOOD_SKILL_MD[:start] + GOOD_SKILL_MD[end:]
            rest = rest.replace("说明关键假设与剩余不确定性。", "说明关键假设。")
            loop = loop.replace("说明关键假设与剩余不确定性。", "说明关键假设。")
            # 垫长正文，使末尾的双闭环超出“前 40% 且 ≤400 字符”的关键位置阈值
            rest = rest.rstrip() + "\n\n## 附录\n" + "细节说明。" * 200 + "\n"
            bad = rest + "\n" + loop
            sk = self._make(Path(td), bad)
            out = Path(td) / "cl.json"
            r = run_script("review_checklist.py", "--skill", str(sk), "--workdir", td,
                           "--json", str(out))
            self.assertEqual(r.returncode, 0)  # warn 级不阻断
            warns = {c["id"] for c in json.loads(out.read_text(encoding="utf-8"))["checks"]
                     if c["status"] == "warn"}
            self.assertIn("body.output_format", warns)
            self.assertIn("body.anti_hallucination", warns)
            self.assertIn("body.key_position", warns)


class TestEnvUtils(unittest.TestCase):
    def test_roundtrip_and_gitignore(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            proj = root / "proj"
            proj.mkdir()
            subprocess.run(["git", "init", "-q", str(proj)], check=True,
                           capture_output=True)  # noqa
            r = run_script("env_utils.py", "missing", "--keys", "K1,K2",
                           "--workdir", str(proj))
            self.assertEqual(as_json(r)["missing"], ["K1", "K2"])
            run_script("env_utils.py", "set", "K1=value1", "K2=v2", "--workdir", str(proj))
            r = run_script("env_utils.py", "get", "K1", "--workdir", str(proj))
            self.assertEqual(as_json(r)["value"], "value1")
            # 脱敏：len>4 保留前 2 位
            r = run_script("env_utils.py", "list", "--workdir", str(proj))
            self.assertEqual(as_json(r)["keys"]["K1"], "va***")
            # gitignore
            r = run_script("env_utils.py", "ensure-gitignore", "--workdir", str(proj))
            self.assertEqual(as_json(r)["action"], "added")
            r = run_script("env_utils.py", "ensure-gitignore", "--workdir", str(proj))
            self.assertEqual(as_json(r)["action"], "exists")
            gi = (proj / ".gitignore").read_text(encoding="utf-8")
            self.assertIn(".agents/runtime/", gi)
            self.assertIn(".agents/out/", gi)
            self.assertNotIn(".agents/\n", gi)
            # 幂等更新不堆空行
            run_script("env_utils.py", "set", "K1=v1b", "--workdir", str(proj))
            text = (proj / ".agents" / "runtime" / ".env").read_text(encoding="utf-8")
            self.assertEqual([l for l in text.splitlines() if l], ["K1=v1b", "K2=v2"])

class TestGenTestReport(unittest.TestCase):
    def test_report_with_bundled_tools(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            write_run(ws / "iteration-1" / "eval-1-demo" / "with_skill", passed=True)
            write_run(ws / "iteration-1" / "eval-1-demo" / "without_skill", passed=False)
            (ws / "gate-state.json").write_text(json.dumps({"review": {"rounds": 2, "confidence": 95, "passed": True},
                                                            "test": {"rounds": 1, "passed": True}}), encoding="utf-8")
            proc = run_script("gen_test_report.py", "--workspace", str(ws), "--skill-name", "demo")
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            data = as_json(proc)
            self.assertEqual(data["degraded"], [], "bundled tools must all run")
            self.assertTrue((ws / "iteration-1" / "benchmark.json").is_file())
            self.assertTrue((ws / "iteration-1" / "benchmark.md").is_file())
            self.assertTrue((ws / "reports" / "review.html").is_file())
            md = (ws / "reports" / "test-report.md").read_text(encoding="utf-8")
            self.assertIn("| with_skill | 1.0 | 1 |", md)
            self.assertIn("| without_skill | 0.0 | 1 |", md)
            self.assertIn("内置脚本", md)
            self.assertIn("评审轮次：2（最终置信度 95%，通过）", md)

    def test_missing_trigger_results_is_only_degraded(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            write_run(ws / "iteration-1" / "eval-1-demo" / "with_skill", passed=True)
            proc = run_script("gen_test_report.py", "--workspace", str(ws), "--skill-name", "demo",
                              "--trigger-results", str(ws / "nope.json"))
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue(any("触发报告" in item for item in as_json(proc)["degraded"]))

    def test_missing_workspace(self):
        proc = run_script("gen_test_report.py", "--workspace", "/nonexistent/xyz", "--skill-name", "x")
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
