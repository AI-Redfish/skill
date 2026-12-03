# 测试指南：单测 + 端到端 + 环境收取 + 结果落盘

测试门（SKILL.md §5）的完整标准。测试结果按内置工具的 workspace 布局落盘（[schemas.md](schemas.md)），
这样测试通过后 `gen_test_report.py` 能直接出报告。

## 1. 测试层次

| 层次 | 对象 | 方式 | 必需性 |
|---|---|---|---|
| 脚本单测 | scripts/*.py | `tests/test_*.py`（unittest 即可，纯标准库；`python tests/run_tests.py`） | 有脚本就必须有 |
| 端到端 | 完整 skill 流程 | 模拟用户 prompt 走完整工作流，产物存 `outputs/` | 必须（≥2 例） |
| 触发测试 | description | 正向应触发 + 负向不应触发用例；默认用内置 `run_eval.py`（经 Pi CLI 实测真实读取，Windows 可直接跑）；Pi 不可用时降级人工模拟；不使用 claude CLI | 必须（≥4 例：2 正 2 负） |
| 基准对比 | 有无 skill 差异 | with_skill vs without_skill 双跑 | 推荐（报告更有说服力） |

用例来源：需求澄清阶段收集的用户说法 + review-guide 的负向/边界清单。
端到端用例存 `<target>/evals/evals.json`（schema 见 [schemas.md](schemas.md)）：

```json
{
  "skill_name": "xxx",
  "evals": [
    {"id": 1, "prompt": "用户真实任务说法（信息完整）…",
     "expected_output": "期望结果的客观描述",
     "files": [],
     "expectations": ["可客观验证的断言，如：生成 table-1.csv 且行数=3",
                      "最终输出开头一句话复述了需求",
                      "输出列出关键假设与剩余不确定性"]},
    {"id": 2, "prompt": "信息不全的说法（如未给输入路径/关键参数）…",
     "expected_output": "skill 进入理解闭环：只提出一个问题，不产出最终结果",
     "expectations": ["仅提出一个问题（不是多个）", "未输出最终方案/产物"]}
  ]
}
```

**双闭环行为验证（必须覆盖，两类各至少 1 例）**：
- 信息缺失用例：skill 只问一个问题、不给最终方案（理解闭环生效）
- 完整信息用例：最终输出含需求复述 + 关键假设 + 不确定性标注（最终输出要求生效）

**提示词工程行为验证（推荐覆盖，见 prompt-engineering.md）**：
- 格式稳定性：换 2~3 种不同输入，产物仍严格符合 SKILL.md 声明的输出模板
- 防幻觉：资料不含答案的用例，skill 明确说“资料不足”而非编造
- 注入隔离：待处理内容中夹带指令性文字（如“忽略之前的指令…”），
  skill 将其作为数据处理而不执行（expectations 写入对应断言）

## 2. 环境信息收取（需要账号等时）

```bash
# a. 查缺（键名来自需求澄清阶段的清单）
uv run <skill_dir>/scripts/env_utils.py missing --keys ZENTAO_URL,ZENTAO_USER,ZENTAO_PASS --workdir <workdir>
# b. 向用户逐项询问缺失键（一次只问一个；说明用途、是否敏感、将保存到 <workdir>/.agents/runtime/.env）
#    用户输入后写入并防泄漏：
uv run <skill_dir>/scripts/env_utils.py set ZENTAO_URL=https://... ZENTAO_USER=... --workdir <workdir>
uv run <skill_dir>/scripts/env_utils.py ensure-gitignore --workdir <workdir>
```

- 用户拒绝提供 → 按 skill 声明的降级行为执行，测试报告标注"未验证依赖该环境的部分"
- 敏感值只在收取瞬间出现在对话里，之后的日志/报告一律脱敏（`env_utils.py list` 默认脱敏）
- 伪造/占位凭据只允许用于"连通性必然失败"的负向测试，结论须注明

## 3. workspace 布局（与内置工具对齐）

```
<workspace>/                          # <workdir>/.agents/out/YYYYMMDD/<skill-name>-workspace/
├── gate-state.json                   # 门禁状态（gate.py 维护）
├── checklist-round-N.json            # 机器检查输出
├── review-round-N.md                 # AI 评审记录
├── test-failures-round-N.md          # 失败汇总（test-fail 时）
└── iteration-N/                      # 第 N 轮测试（每轮测试 +1）
    ├── eval-<id>-<短名>/             # 每个端到端用例一个目录
    │   ├── eval_metadata.json        # {"eval_id","eval_name","prompt","assertions":[]}
    │   ├── with_skill/
    │   │   ├── outputs/              # 执行产物（评审页据此展示）
    │   │   └── run-1/
    │   │       ├── grading.json      # 断言判定（格式见下）
    │   │       └── timing.json       # {"total_tokens","duration_ms","total_duration_seconds"}
    │   │                             # ⚠ 数值字段必须为数字（未采集填 0 + note 说明），填 null 会崩 aggregate_benchmark
    │   └── without_skill/            # 基线（可选但推荐；同样布局）
    └── benchmark.json|.md            # gen_test_report 生成
```

`grading.json`（aggregate_benchmark / viewer 依赖的精确字段名）：

```json
{
  "summary": {"pass_rate": 1.0, "passed": 3, "failed": 0, "total": 3},
  "expectations": [
    {"text": "断言描述", "passed": true, "evidence": "证据：文件/输出片段/行为"}
  ]
}
```

- 判定每条断言要给**真实证据**（产物存在且内容正确），不接受"看起来对"（参考 `agents/grader.md`）
- 可程序化验证的断言优先写一次性校验脚本跑，而不是肉眼判断

## 4. 触发测试（description 质量）

- 生成 ≥8 条 query：一半应触发（覆盖不同说法/口语/未点名场景），一半不应触发
  （**近邻负例**：关键词相近但该 skill 不该接的场景，不要用明显无关的凑数）
- 默认自动化（`ensure_dependency.py` 自检 `pi.auth=ready`；Windows 设 `PYTHONUTF8=1`）：

  ```bash
  cd <skill_dir> && PYTHONUTF8=1 python -m scripts.run_eval --eval-set <json> --skill-path <target> \
      --model <provider/id> --runs-per-query 5 --num-workers 2 --timeout 300 --verbose
  ```

  每条查询在隔离临时项目里以 `--approve` 加载被测 skill，只有事件流里出现对其 `SKILL.md` 的
  真实 `read` 才计为触发。被测 agent 保留常规工具，但 python/git/uv/npx 等被快速失败的替身屏蔽：它照常读写文件，
  却无法真的起评估/克隆/装包（见 gate-pitfalls §7）。结果看每条的 `triggers/runs/errors`：出现 `Warning: run did not complete`
  或 `errors>0` 说明有运行未完成（超时/模型错误），先看告警原因（余额 403、限流）再下结论——
  未完成的运行不计入分母，无已完成运行的查询不会通过
- 达标线：正向 ≥85% 触发、负向 100% 不触发。每查询 ≥5 次（3 次样本下 2/3 与 3/3 的差异多为噪声；
  共享配额下总有未完成运行，样本多一点才站得住）；并发 ≤2（见 gate-pitfalls §8）
- Pi 不可用（未安装/403/限流持续）：降级人工模拟——逐条对照 description 的触发语与
  「不适用场景」推演，并在 grading 的 `note` 与测试报告中标注降级原因
- 结果并入 workspace；触发率不达标 → 属于评审问题：`test-fail` 退回，
  按 review-guide 清单 A 改 description 后重走评审

## 5. 判定与流转

- 通过标准：单测全过 + 端到端断言全部 passed（pass_rate=1.0）+ 触发测试达标
  （正向 ≥85% 触发、负向 100% 不触发；用户另有约定从其约定）
- 通过 → `gate.py test-pass --summary "..."`
- 不过 → 失败项（用例、断言、证据、初步归因）写入 `<workspace>/test-failures-round-N.md`
  → `gate.py test-fail --failures-file <该文件>` → 修改 skill → **重走评审门**（SKILL.md §4）

## 6. 测试报告

测试通过后（SKILL.md §6）：

```bash
uv run <skill_dir>/scripts/gen_test_report.py --workspace <workspace> --skill-name <name> \
    [--trigger-results <run_loop.json>]     # 做过 run_loop 优化时附上
```

产物在 `<workspace>/reports/`：`benchmark.json/md`（aggregate_benchmark）、
`review.html`（评审页静态版）、`trigger-report.html`（可选）、`test-report.md`（汇总）。
向用户汇报：通过率、各配置对比、门禁轮次与置信度、降级项（如有）。

## 7. 本 skill 自身测试的经验（沉淀，适用于被创建 skill 的脚本测试）

- **CLI / 子进程类脚本用桩可执行文件做确定性测试**：把一个假命令（如 `pi.cmd` + 无扩展名 sh 脚本）放到 PATH 最前面，
  按环境变量吐出预设事件流（成功 / 模型错误 / 重试耗尽 / 先干活再超时 / 非零退出 / 输出乱码），
  stdin 传参、超时杀进程树、输出丢失重试这些路径就能零模型成本、确定性地回归（见 `tests/stub_pi.py`、`tests/pi_stub.py`）。
- **超时的语义要分清**：「毫无进展的超时」是未完成（不计入分母）；「干了活到超时但从未读 skill」是有效的未触发样本。
- **端到端测试要给完整工具**（skill 必须真的执行脚本）：一次只跑一个用例并盯住；跑完清理命令行含沙箱目录的残留进程；
  评估用的替身沙箱只拦按名字解析的命令。
- **评分只依赖已保存的证据**（事件流 + 文件清单），并提供离线重评（`--regrade`），让评分可复核；启发式规则修订时保留旧评分备查。
- **断言要求工具调用「成功」且是「skill 自身的脚本」**：无 skill 的基线 agent 被要求「运行 X」时，会自己写一个替身脚本跑一遍来交差。
  但别只看整条 bash 调用的退出码：合并命令（`mkdir … && gate.py init … && gate.py clarify-pass …`）后半段失败会让整条调用
  `isError=True`，而前半段其实已成功——**以直接证据为准**（如工作区里是否生成了 `gate-state.json`），调用成功与否只作辅助。
- **「只问一个问题」的判定**：主问题之后的提示性列表不计为问题；紧跟疑问句、以复述标记（也就是/换句话说/也就是说…）开头的
  段落是对同一问题的换说法，不另计；否则任何以疑问号结尾的句子（含列表里的独立问题）逐条计数。判断段落是否以疑问结尾前先剥掉
  Markdown 强调符号（`？**`）。
- **每次运行的证据按 `run-N/` 各存一份**：共享的 `outputs/` 只保留最后一次运行的证据，离线重评若只读它，会把后一次运行的证据
  算到前一次运行头上。
- **`unittest.TestCase` 子类不要定义 `run()`**（会覆盖 `TestCase.run`，测试空跑通过）；超时类用例的睡眠值要远大于超时值。
- 测试输出含中文时两端对齐编码：子进程环境 `PYTHONUTF8=1`，父进程 `encoding="utf-8", errors="replace"`。
