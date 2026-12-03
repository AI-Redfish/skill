#!/usr/bin/env python3
"""_tmpdirs.py — prd-techdoc 脚本共用的临时目录定位（纯标准库，被 check-mermaid.py / render-html.py import）。

规则 11：临时脚本与临时内容统一放 <运行时工作空间>/.agents/out/YYYYMMDD/prd-techdoc/tmp/，
不落系统 TEMP（非 git 托管，参与 15 天清理）。
"""
from __future__ import annotations

import time
from pathlib import Path

SKILL_NAME = "prd-techdoc"


def tmp_root(work_dir: Path | str | None = None) -> Path:
    """返回并创建 <work-dir>/.agents/out/YYYYMMDD/prd-techdoc/tmp/。

    work_dir 为 skill 运行时工作目录（.agents/runtime/.env 所在目录），缺省为当前目录。
    目录无法创建时直接抛 OSError，由调用方决定是否致命；不退回系统 TEMP。
    """
    base = Path(work_dir).expanduser().absolute() if work_dir else Path.cwd()
    root = base / ".agents" / "out" / time.strftime("%Y%m%d") / SKILL_NAME / "tmp"
    root.mkdir(parents=True, exist_ok=True)
    return root
