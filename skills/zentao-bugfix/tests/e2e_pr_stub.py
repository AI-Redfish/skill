#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PR 创建命令替身（测试专用）：AUTO_PR_CMD 模板 `python <本文件> {head} {base}`，打印假 PR 链接。"""
import sys
print("creating PR from %s to %s" % (sys.argv[1] if len(sys.argv) > 1 else "?", sys.argv[2] if len(sys.argv) > 2 else "?"))
print("https://pr.mock/owner/repo/pull/7")
