#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""tests/run_tests.py - skill-creator 脚本回归测试（纯标准库 unittest）

覆盖范围：
- pi_cli：JSONL 事件流解析、最终文本提取、错误流识别；用桩 ``pi``（tests/stub_pi.py）
  验证 stdin 传 prompt、超时杀进程树、输出丢失重试、退出码与 stderr 上报
- improve_description：``<new_description>`` 解析、超长重写、模型错误必须抛错、transcript 落盘
- run_eval：SKILL.md 真实读取检测、聚合与阈值判定、worker 失败必须告警

默认不调用真实模型；设置 ``PI_INTEGRATION=1``（可选 ``PI_MODEL=provider/id``）时
额外跑一条真实 Pi CLI 往返用例。

需要 Python 3.10+（脚本注解使用 `X | None`）。用法（cwd = skill-creator 根目录）：
    python tests/run_tests.py            # 或 uv run tests/run_tests.py
    python -m unittest discover -s tests -t . -v

退出码：0 = 全部通过（SKIP 不计入失败）；1 = 存在 FAIL/ERROR。
"""

import sys
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))


def main() -> int:
    if not sys.flags.utf8_mode:
        # Windows 控制台可能是 GBK；测试输出含中文与特殊字符，统一按 UTF-8 输出
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                try:
                    stream.reconfigure(encoding="utf-8", errors="replace")
                except (ValueError, OSError):
                    pass
    suite = unittest.defaultTestLoader.discover(
        str(SKILL_ROOT / "tests"), pattern="test_*.py", top_level_dir=str(SKILL_ROOT)
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(
        f"\n[结果] tests={result.testsRun} PASS={result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped)} "
        f"FAIL={len(result.failures)} ERROR={len(result.errors)} SKIP={len(result.skipped)}"
    )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
