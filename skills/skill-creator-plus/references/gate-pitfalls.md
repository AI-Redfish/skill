# 门禁与评估实操坑位（gate & eval pitfalls）

> 内容：走 skill-creator-plus 门禁流程与触发评估时的 6 个实测坑位（参数必填、
> 依赖路径、eval-set 格式差异、触发评估全 0、候选描述不生效、子进程 stdout 为 None）及降级处理路径。
> 何时读：运行 gate.py / gen_test_report.py / run_eval.py 遇参数报错、
> 「未找到 skill-creator 依赖」、`TypeError: string indices`、触发率全 0、
> `'NoneType' object has no attribute …` 时；或每次准备触发评估前。
> 来源：2026-11-29 qa-testing v2.1.0 优化会话实测（Windows 11 + Python 3.12 + uv）。

## 1. gate.py 子命令必带 `--workspace`

- 现象：`clarify-pass` 等子命令报 `error: the following arguments are required: --workspace`。
- 原因：`--workspace` 是每个子命令的必填参数，`gate.py init` 时传过不代表后续记住。
- 处理：每次调用都带全
  `--workspace <workdir>/<skill-name>-workspace`（状态文件 `gate-state.json` 所在目录）。

## 2. gen_test_report.py 报「未找到 skill-creator 依赖」→ 显式 `--dep`

- 现象：多工作空间/多仓库环境下自动探测依赖失败，报告生成中断。
- 处理：显式指定官方副本路径：
  `--dep <workdir>/.agents/skills/skill-creator`（即 ensure_dependency.py 输出的 `path`）。

## 3. run_eval.py 的 eval-set 格式与端到端 evals.json 不同

- 现象：直接把 `evals/evals.json` 喂给 run_eval 报
  `TypeError: string indices must be integers, not 'str'`（脚本取 `item["query"]`）。
- 原因：触发评估用例集格式是 `[{"query": ..., "should_trigger": bool}, ...]`；
  端到端用例集是 `{"skill_name", "evals": [{"id", "prompt", "expected_output",
  "files", "expectations"}]}`。
- 处理：复用端到端用例做触发评估时先做字段映射
  （`prompt → query`；负向用例 `should_trigger=false`），转换后的小文件放 workspace。

## 4. 触发评估全部 0 触发 / 全部失败

- 旧现象（claude CLI 时代）：所有 query `trigger_rate=0.0`，stderr 反复出现
  `[WinError 10038] 在一个非套接字上尝试了一个操作`。
- 现状（2026-11-30）：官方 `run_eval.py` 改经 Pi CLI 后在 Windows 原生可跑（实测 48 次运行）。
- 新现象：全部 0 触发而负向「全过」。判定：**数据无效**，不是触发率差；不要据此 test-fail 改 description。
  先看 stderr 的 `Warning: run did not complete for '<query>': …` 与结果里的 `errors` 字段：
  - `403 INSUFFICIENT_BALANCE` / 自动重试耗尽 → 换 provider/model（`pi auth check`），重跑
  - `no events (exit code N)` → 检查 `pi` 是否在 PATH、项目是否被信任（脚本已自动传 `--approve`，
    手拼命令漏掉它会得到假阴性/假触发）
  - `timed out` → 调大 `--timeout`（单次运行常见 60~120s，默认 30s 不够）
- 未完成的运行不计入触发率分母；无已完成运行的查询不会通过。

## 5. `--description` / loop 提案「不生效」

- 旧问题：worker 只要拿到 skill 路径就整目录拷贝原 SKILL.md，候选描述从未被测量。
- 现状：副本的 frontmatter `description` 会被替换为被测描述（写成 JSON 双引号标量，Pi 的 YAML
  解析器按原文还原；含引号/换行/中文已交叉验证）。
- 评估进行中不要修改被测 skill 目录：每次运行开始时才拷贝，改到一半会让各次测到不同内容。

## 6. 子进程 `stdout` 变 `None`

- `subprocess.run(..., text=True)` 不指定 `encoding`，子进程输出与父进程 locale（GBK）不一致时
  读线程抛 `UnicodeDecodeError`，`communicate()` 返回 `None`，业务报错点却在后续 `.decode`/`json.loads`。
- 自写脚本一律 `encoding="utf-8", errors="replace"` + 子进程环境注入 `PYTHONUTF8=1`（两端对齐）；
  只读字节再自行解码更稳。细节见 [windows-encoding.md](windows-encoding.md)。
