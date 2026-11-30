# 门禁与评估实操坑位（gate & eval pitfalls）

> 内容：走 skill-creator-plus 门禁流程与触发评估时的 4 个实测坑位（参数必填、
> 依赖路径、eval-set 格式差异、Windows 子进程失败）及降级处理路径。
> 何时读：运行 gate.py / gen_test_report.py / run_eval.py 遇参数报错、
> 「未找到 skill-creator 依赖」、`TypeError: string indices`、
> `[WinError 10038]` 时；或每次准备触发评估前。
> 来源：2026-11-29 qa-testing v2.1.0 优化会话实测（Windows 11 + Python 3.12 + uv）。

## 1. gate.py 子命令必带 `--workspace`

- 现象：`clarify-pass` 等子命令报 `error: the following arguments are required: --workspace`。
- 原因：`--workspace` 是每个子命令的必填参数，`gate.py init` 时传过不代表后续记住。
- 处理：每次调用都带全
  `--workspace <workdir>/<skill-name>-workspace`（状态文件 `gate-state.json` 所在目录）。

## 2. gen_test_report.py 报「未找到 skill-creator 依赖」→ 显式 `--dep`

- 现象：多工作空间/多仓库环境下自动探测依赖失败，报告生成中断。
- 处理：显式指定官方副本路径：
  `--dep <workdir>/.agents/runtime/skills/skill-creator`（即 ensure_dependency.py 输出的 `path`）。

## 3. run_eval.py 的 eval-set 格式与端到端 evals.json 不同

- 现象：直接把 `evals/evals.json` 喂给 run_eval 报
  `TypeError: string indices must be integers, not 'str'`（脚本取 `item["query"]`）。
- 原因：触发评估用例集格式是 `[{"query": ..., "should_trigger": bool}, ...]`；
  端到端用例集是 `{"skill_name", "evals": [{"id", "prompt", "expected_output",
  "files", "expectations"}]}`。
- 处理：复用端到端用例做触发评估时先做字段映射
  （`prompt → query`；负向用例 `should_trigger=false`），转换后的小文件放 workspace。

## 4. Windows 下 run_eval 全部查询失败（WinError 10038）

- 现象：所有 query（正向+负向）`trigger_rate=0.0`，stderr 反复出现
  `[WinError 10038] 在一个非套接字上尝试了一个操作`。
- 判定：正负向全 0 = 数据无效，是官方脚本 ProcessPoolExecutor + 子进程在 Windows 的
  兼容问题，**不代表 skill 触发率差**；不要据此触发 test-fail 改 description。
- 处理：按 testing-guide 降级人工模拟触发判定（逐条对照 description 触发语与
  不适用场景），在 grading/timing 的 `note` 与测试报告中标注降级原因；
  需要官方触发数据时在 WSL/Linux 重跑 run_eval。
