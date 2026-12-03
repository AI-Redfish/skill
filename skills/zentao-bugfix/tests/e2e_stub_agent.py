#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""替身 Agent（测试专用）：按 SKILL.md 流程确定性完成一个 Bug 的分析→ready→修复→report→finish。

两种调用方式：
1. 监听器 custom 适配器：`python e2e_stub_agent.py <model> <prompt_file>`（AGENT_CUSTOM_CMD 模板
   `python <本文件> {model} {prompt_file}`）。提示词是「意图提取」时输出 JSON；是「修复」时解析可信上下文后执行。
2. 直接模式（批量/单 Bug 演练）：`python e2e_stub_agent.py --project P --workspace W --report-dir D --mode M --bug ID`

环境变量：STUB_MODE=normal|awaiting_evidence|overlap；STUB_FILE（修改的文件，默认 a.txt）；STUB_CONTENT。
退出码：0 成功；1 失败（原因到 stderr）。
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPT = SKILL_DIR / "scripts" / "bugfix.py"
ENV = dict(os.environ, PYTHONUTF8="1")
CHECK = '"%s" -c "print(1)"' % sys.executable
PLACEHOLDER = re.compile(r"（待填写[^）]*）")


def run(args, project):
    p = subprocess.run([sys.executable, str(SCRIPT), *args, "--project", str(project)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=ENV)
    if p.returncode:
        sys.stderr.write("[stub] %s 失败(%s)\n%s\n" % (" ".join(args[:2]), p.returncode, (p.stderr or p.stdout)[-800:]))
        raise SystemExit(1)
    return p.stdout


def fill(path, extra_after_heading=None):
    text = Path(path).read_text(encoding="utf-8")
    text = PLACEHOLDER.sub("替身 Agent 已补全。", text)
    if extra_after_heading:
        lines = text.splitlines()
        for i, line in enumerate(lines):
            if line.startswith("## 2. 问题归属"):
                lines[i + 1:i + 1] = ["", *extra_after_heading]
                break
        text = "\n".join(lines)
    Path(path).write_text(text, encoding="utf-8")


def fix(project, workspace, report_dir, mode, bug_id):
    project, workspace, report_dir = Path(project), Path(workspace), Path(report_dir)
    awaiting = os.environ.get("STUB_MODE") == "awaiting_evidence"
    verdict = (["**结论**: 待确认", "**排查状态**: 等待用户补充", "**改动范围**: 仅当前工作空间"] if awaiting else
               ["**结论**: 后端问题（替身 Agent，置信度高）", "**改动范围**: 仅当前工作空间"])
    for name in ("analysis.md", "solution.md"):
        fill(report_dir / name, verdict if name == "analysis.md" else None)
    if mode == "report":
        run(["report", bug_id], project)
        fill(report_dir / "fix-report.md")
        run(["render-html", bug_id], project)
        return
    if awaiting:
        run(["report", bug_id], project)
        fill(report_dir / "fix-report.md")
        run(["render-html", bug_id], project)
        return
    if mode == "worktree":
        run(["render-html", bug_id, "--analysis-only"], project)      # worktree 模式不 ready/不提交
    else:
        run(["ready", bug_id], project)
    target = workspace / os.environ.get("STUB_FILE", "a.txt")
    target.write_text((target.read_text(encoding="utf-8") if target.exists() else "") +
                      os.environ.get("STUB_CONTENT", "fixed by stub %s\n" % bug_id), encoding="utf-8")
    run(["report", bug_id], project)
    fill(report_dir / "fix-report.md")
    if mode in ("inplace", "group"):
        run(["finish", bug_id, "--check-command", CHECK, "--files", target.name], project)
    else:
        run(["render-html", bug_id], project)


def parse_prompt(text):
    """从修复提示词的可信上下文取 prepared JSON；意图提取提示词返回 'extract'。"""
    if "禅道 bug 修复触发器" in text:
        return "extract"
    start = text.find("{", text.find("可信执行上下文"))
    data, _ = json.JSONDecoder().raw_decode(text[start:])
    m = re.search(r"修复禅道 Bug (\d+)", text)
    data["bug_id"] = data.get("bug_id") or (m.group(1) if m else "")
    return data


def main():
    argv = sys.argv[1:]
    if argv and argv[0] == "--project":
        ap = argparse.ArgumentParser()
        ap.add_argument("--project", required=True)
        ap.add_argument("--workspace", required=True)
        ap.add_argument("--report-dir", required=True)
        ap.add_argument("--mode", required=True)
        ap.add_argument("--bug", required=True)
        a = ap.parse_args(argv)
        fix(a.project, a.workspace, a.report_dir, a.mode, a.bug)
        return 0
    prompt_file = next((a for a in argv if a.endswith(".txt") and Path(a).is_file()), None)
    text = Path(prompt_file).read_text(encoding="utf-8") if prompt_file else " ".join(argv)
    data = parse_prompt(text)
    if data == "extract":
        body = text.split("消息正文：", 1)[-1]
        nums = re.findall(r"\d+", body)
        print(json.dumps({"is_bugfix": bool(nums), "bug_id": nums[0] if nums else None,
                          "reason": "stub"}, ensure_ascii=False))
        return 0
    fix(data["project"], data["workspace"], data["report_dir"], data["mode"], data["bug_id"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
