#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""tests/run_tests.py - skill-creator-plus 回归测试（纯标准库 unittest）

发现并运行本目录下全部 ``test_*.py``，以 skill 根目录为 ``top_level_dir``，因此测试里可以直接
``from scripts import ...`` 与 ``from tests import ...``。

默认不调用真实模型；设置 ``PI_INTEGRATION=1``（可选 ``PI_MODEL=provider/id``）时额外跑一条真实
Pi CLI 往返用例（tests/test_pi_cli.py）。调用 git / pi 的用例在缺失对应命令时会跳过或按降级断言。

用法（cwd = skill-creator-plus 根目录）：
    python tests/run_tests.py            # 或 uv run tests/run_tests.py
    python -m unittest discover -s tests -t . -v

需要 Python 3.10+。退出码：0 = 全部通过（SKIP 不计入失败）；1 = 存在 FAIL/ERROR。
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
    passed = result.testsRun - len(result.failures) - len(result.errors) - len(result.skipped)
    print(f"\n[结果] tests={result.testsRun} PASS={passed} FAIL={len(result.failures)} "
          f"ERROR={len(result.errors)} SKIP={len(result.skipped)}")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
