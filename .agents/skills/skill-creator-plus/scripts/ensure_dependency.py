#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ensure_dependency.py — 运行环境与内置能力自检（每次触发本 skill 时先跑，见 SKILL.md §0）。

自 2026-11-30 起 skill-creator 已并入本 skill：不再从网络安装或更新任何依赖，只检查
1. Python 版本（内置脚本使用 `X | None` 注解，需 3.10+）；
2. 内置能力文件是否齐全（能力表 capabilities，见 references/dependency.md）；
3. 可选依赖 PyYAML：缺失时 quick_validate / package_skill 走内置降级解析，或用
   `uv run --with pyyaml` 做严格 YAML 校验；
4. Pi CLI：触发评估与描述优化经 `pi -p` 运行；给定 --provider（或环境变量 PI_PROVIDER）时
   顺带检查登录态（`pi auth check`，不输出任何凭据）。

用法：
  python ensure_dependency.py [--provider NAME] [--json OUT]

输出：JSON 到 stdout（status: ok | degraded；capabilities 能力表；missing_capabilities；
python / pyyaml / pi 自检结果；hints 引导）。日志到 stderr。
退出码：0 = 自检完成（有无降级都返回 0，降级看 status 与 hints）；2 = 参数/输入错误。
纯标准库，Python 3.10+；uv run 与 python 直跑均可。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
MIN_PYTHON = (3, 10)

# 能力名 -> 相对 SKILL_DIR 的路径；目录能力以 is_dir 判定
CAPABILITY_FILES = {
    "validate": "scripts/quick_validate.py",        # SKILL.md 快速校验（PyYAML 可选）
    "package": "scripts/package_skill.py",          # 打包 .skill（zip）
    "eval": "scripts/run_eval.py",                  # 触发率评估（Pi CLI）
    "improve": "scripts/improve_description.py",    # 描述优化（Pi CLI 单次补全）
    "loop": "scripts/run_loop.py",                  # eval + improve 闭环
    "loop_report": "scripts/generate_report.py",    # run_loop 输出转 HTML
    "benchmark": "scripts/aggregate_benchmark.py",  # 汇总 grading.json 基准
    "viewer": "eval-viewer/generate_review.py",     # 评审页（支持 --static）
    "viewer_assets": "eval-viewer/viewer.html",
    "review_page_template": "assets/eval_review.html",
    "agents": "agents",                             # 评审助手（grader/analyzer/comparator）
    "playbook": "references/creation-playbook.md",  # 创建与优化操作手册
}
DIR_CAPABILITIES = {"agents"}


def log(msg: str) -> None:
    print(f"[ensure_dependency] {msg}", file=sys.stderr)


def capability_map() -> dict:
    """按能力探测内置文件是否齐全。"""
    caps = {}
    for cap, rel in CAPABILITY_FILES.items():
        path = SKILL_DIR / rel
        caps[cap] = path.is_dir() if cap in DIR_CAPABILITIES else path.is_file()
    return caps


def python_version_ok() -> tuple[bool, str]:
    version = ".".join(map(str, sys.version_info[:3]))
    return sys.version_info >= MIN_PYTHON, version


def pyyaml_available() -> bool:
    return importlib.util.find_spec("yaml") is not None


def pi_status(provider: str | None) -> dict:
    """Pi CLI 是否在 PATH；给定 provider 时检查登录态。不读取、不输出任何凭据。"""
    found = shutil.which("pi") or shutil.which("pi.cmd")
    status = {"found": bool(found), "path": found, "auth": "not_checked"}
    if not found:
        return status
    if not provider:
        status["auth"] = "not_checked"
        return status
    try:
        proc = subprocess.run(
            [found, "auth", "check", "--provider", provider],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        status["auth"] = "error"
        status["auth_error"] = f"{type(exc).__name__}: {exc}"
        return status
    answer = (proc.stdout or "").strip().splitlines()
    verdict = answer[0].strip() if answer else ""
    if verdict in ("ready", "not_ready", "invalid"):
        status["auth"] = verdict
    else:
        status["auth"] = "error"
        status["auth_error"] = (proc.stderr or proc.stdout or "").strip()[-300:]
    return status


def main() -> int:
    parser = argparse.ArgumentParser(description="skill-creator-plus 运行环境与内置能力自检")
    parser.add_argument("--provider", default=os.environ.get("PI_PROVIDER") or None,
                        help="Pi 的 provider 名（如 zai-coding-plan）：给定则顺带检查登录态")
    parser.add_argument("--json", dest="json_out", default=None, help="结果同时写入该 JSON 文件")
    args = parser.parse_args()

    hints: list[str] = []
    py_ok, py_version = python_version_ok()
    if not py_ok:
        hints.append(f"需要 Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+（当前 {py_version}），否则内置脚本无法导入")

    caps = capability_map()
    missing = [cap for cap, ok in caps.items() if not ok]
    if missing:
        hints.append("内置能力缺失：" + ", ".join(missing) + "——skill 目录不完整，请从仓库重新同步 skills/skill-creator-plus")

    pyyaml = pyyaml_available()
    if not pyyaml:
        hints.append("未安装 PyYAML：quick_validate / package_skill 使用内置降级解析（规则一致）；"
                     "需要严格 YAML 校验时用 `uv run --with pyyaml python -m scripts.quick_validate <target>`")

    pi = pi_status(args.provider)
    if not pi["found"]:
        hints.append("未找到 Pi CLI：触发评估（run_eval）与描述优化（run_loop）不可用，按 testing-guide §4 降级为人工模拟")
    elif pi["auth"] == "not_ready":
        hints.append(f"Pi provider {args.provider} 未就绪：先 `pi auth check --provider {args.provider}`，"
                     "余额不足（403）时更换 provider/model")
    elif pi["auth"] == "error":
        hints.append("Pi 登录态检查失败：" + pi.get("auth_error", "unknown"))

    status = "ok" if (py_ok and not missing) else "degraded"
    result = {
        "status": status,
        "skill_dir": str(SKILL_DIR),
        "python": {"ok": py_ok, "version": py_version},
        "capabilities": caps,
        "missing_capabilities": missing,
        "pyyaml": pyyaml,
        "pi": pi,
        "hint": "；".join(hints) if hints else "环境与内置能力齐全",
    }
    if pi["found"] and pi["auth"] == "not_checked":
        result["hint"] += "（未检查 Pi 登录态：需要时加 --provider <name>）"

    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if hints:
        log("自检有提示项，见 hint")
    return 0


if __name__ == "__main__":
    sys.exit(main())
