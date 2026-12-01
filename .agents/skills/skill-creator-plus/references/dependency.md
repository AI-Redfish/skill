# 内置工具与依赖

> 2026-11-30：`skill-creator` 已并入本 skill（脚本在 `scripts/`，操作手册在
> [creation-playbook.md](creation-playbook.md)）。原「安装 / 更新官方 skill-creator」机制
> （git clone / tarball / npx 安装、管理标记 `.scp-install.json`、14 天静默更新、
> `SKILL_CREATOR_PLUS_DEP_PATH`、`--dep`）**已全部移除**：本 skill 不再从网络安装或更新任何依赖。
> 每次触发先跑 `python <skill_dir>/scripts/ensure_dependency.py`（SKILL.md §0）。

## 运行环境

| 需求 | 用途 | 缺失时 |
|---|---|---|
| Python 3.10+ | 全部脚本（注解使用 `X \| None`） | 升级解释器 |
| Pi CLI（`pi -p`，已登录；`pi auth check --provider <name>` 为 ready） | 触发评估 `run_eval`、description 优化 `run_loop` / `improve_description` | 按 [testing-guide.md](testing-guide.md) §4 人工模拟，报告标注 |
| PyYAML（可选） | `quick_validate` 的严格 YAML 校验 | 自动走内置降级解析（校验规则一致）；需要严格解析时 `uv run --with pyyaml python -m scripts.quick_validate <target>` |
| uv（可选） | PEP 723 脚本隔离执行 | `python` 直跑 |
| git（仅测试 `env_utils.py ensure-gitignore` 时用到） | 定位 git 根 | 不在 git 仓库内时返回 `action=no_git` |

共享模型配额提示：触发评估每次运行都是一个 Pi 会话，`--num-workers` 建议 ≤2（多会话共用同一
provider 时 3 并发即频繁 429）；未完成的运行不计入触发率，结果里看 `errors` / `error_details`。

## 内置能力表

`ensure_dependency.py` 输出的 `capabilities` 即下表（缺失项列入 `missing_capabilities`，
说明 skill 目录不完整，应从仓库重新同步）：

| 能力 | 文件（相对 skill 根） | 运行方式 | 本流程用途 |
|---|---|---|---|
| validate | `scripts/quick_validate.py` | `cd <skill_dir> && python -m scripts.quick_validate <target>` | 辅助校验（更强的是本 skill 的 `review_checklist.py`） |
| package | `scripts/package_skill.py` | `python -m scripts.package_skill <target> <输出目录>` | 打包 `.skill`（zip） |
| eval | `scripts/run_eval.py` | `python -m scripts.run_eval --eval-set <json> --skill-path <target> --model <provider/id> --runs-per-query 5 --num-workers 2 --verbose` | 触发率评估（Pi CLI） |
| improve | `scripts/improve_description.py` | `python -m scripts.improve_description --eval-results <json> --skill-path <target> --model <provider/id>` | description 优化（单次文本补全） |
| loop | `scripts/run_loop.py` | `python -m scripts.run_loop --eval-set <json> --skill-path <target> --model <provider/id> --report <html> --no-browser --results-dir <dir>` | eval + improve 闭环 |
| loop_report | `scripts/generate_report.py` | `python -m scripts.generate_report <run_loop.json> -o report.html` | 闭环结果转 HTML |
| benchmark | `scripts/aggregate_benchmark.py` | 由 `gen_test_report.py` 调用 | 汇总 grading.json |
| viewer | `eval-viewer/generate_review.py`（+ `viewer.html`） | 由 `gen_test_report.py` 调用（`--static`） | HTML 评审页 |
| review_page_template | `assets/eval_review.html` | 触发评估用例给用户过目时套用 | 评估集评审页模板 |
| agents | `agents/{grader,analyzer,comparator}.md` | 读取 | AI 评审参考（证据标准、分析视角、盲比） |
| playbook | `references/creation-playbook.md` | 读取 | 创建与优化 skill 的操作手册 |
| schemas | `references/schemas.md` | 读取 | evals.json / grading.json / benchmark.json 字段 |

## 调用方式备忘

- 以 `scripts.` 包方式互导的脚本（run_eval / run_loop / improve_description / generate_report /
  aggregate_benchmark / package_skill / quick_validate）必须在 skill 根目录以模块方式运行：
  `cd <skill_dir> && python -m scripts.<name>`；`eval-viewer/generate_review.py` 是独立入口，任意 cwd。
- 触发评估机制（Pi CLI、`--approve` 项目信任、替身沙箱、未完成运行上报、候选描述写回副本
  frontmatter）见 testing-guide §4 与 gate-pitfalls §4–§7。
- Windows 下 `PYTHONUTF8=1`；`gen_test_report.py` 已为子进程两端对齐编码。
- `package_skill.py` 省略输出目录时把 `.skill` 写到**当前目录**：务必传产物目录，不要落在 skill 目录里。
- `aggregate_benchmark.py` 无基线时 delta 为空、不输出「Config B 0%」；运行数按实际统计。

## 从 1.4.x 升级到 2.0.0

- 删除项目里的外部副本 `.agents/skills/skill-creator`（不再被引用）；`SKILL_CREATOR_PLUS_DEP_PATH`、
  `.scp-install.json` 均不再使用
- `ensure_dependency.py`：不再安装，退出码恒为 0，是否有降级看 `status` / `hint`；参数只剩 `--provider`、`--json`
- `gen_test_report.py`：不再接受 `--dep`
- 旧的 `ensure_dependency.py` 会在副本龄期 ≥14 天时静默整目录替换——这一风险随机制移除而消失
