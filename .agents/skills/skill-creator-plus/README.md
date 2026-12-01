# skill-creator-plus

自包含的 Skill 创建器（元技能）：帮用户**设计、编写、评审、测试、出报告、交付**一个 agent skill，
并以强制质量门禁（机器检查 + AI 双评审 + 95% 置信度 + 测试门）保证产出质量。

> 2026-11-30 起原 `skill-creator`（AI-Redfish/skill 的 `skills/skill-creator`，上游 anthropics/skills）
> **已并入本 skill**：脚本在 `scripts/`，操作手册在 [references/creation-playbook.md](references/creation-playbook.md)，
> Apache-2.0 许可见 `LICENSE-skill-creator.txt`。不再需要安装任何外部 skill；`ensure_dependency.py`
> 只做环境与内置能力自检，不联网。

## 与原官方 skill-creator 的差异

| 维度 | 原官方 skill-creator | skill-creator-plus |
|---|---|---|
| 双闭环 | 无 | **理解闭环**（先提问/每次只问一个/十要素/95% 信心把门）+ **输出审查闭环**（审查-修正-再审查到 95%），并作为强制章节内嵌到生成的 skill |
| 自我沉淀 | 无 | **每次对话结束检查沉淀**：本 skill 与生成的 skill 都会在对话结束前检查是否有可回流的通用经验，询问用户确认后小步修改自身并递增版本 |
| 流程 | 建议性循环，可跳步 | `gate.py` 状态机强制：**评审不过不测试，测试不过回评审** |
| 评审 | 人工 + 可选子代理 | 机器清单（`review_checklist.py`）+ AI 双评审 + **95% 置信度放行** |
| 测试 | 交互式 eval 循环 | 统一 workspace 落盘（官方 schema），失败自动退回评审 |
| 报告 | 手工调多个脚本 | `gen_test_report.py` 一键调内置脚本出 benchmark + HTML 评审页 + 汇总 |
| 触发评估 / description 优化 | 依赖 claude CLI | 经 **Pi CLI**（`pi -p`）运行：隔离临时项目、真实读取判定、替身沙箱、未完成运行显式上报 |
| 产出规范 | 通用建议 | 硬规范：Python 优先、uv (PEP 723)、重复操作脚本化、环境信息集中 `.agents/runtime/.env`、SKILL.md 按提示词工程规范编写、**输出精简内嵌**（缺失为 error 级） |
| 依赖 | 手工安装 | **全部内置**；`ensure_dependency.py` 自检 Python / Pi / PyYAML / 内置能力表（不联网、不自动更新） |

## 使用

把本目录放入 agent 的 skills 目录（或项目 `.agents/skills/`），对 AI 说：

> 帮我写一个 skill：……（描述需求）

流程：环境自检 → **理解闭环（一次一问到 95% 信心）** → 编写 → 评审门（机器+双评审+95%）→ 测试门（环境收取+测试）
→ 内置脚本测试报告 → 按最终输出要求交付（复述需求+方案+假设/不确定性+95% 论证）→ **每次对话结束沉淀检查**。
详见 [SKILL.md](SKILL.md)；创建与优化的具体做法见 [references/creation-playbook.md](references/creation-playbook.md)。

## 脚本（纯标准库，Python 3.10+，python/uv run 均可）

| 脚本 | 用途 | 运行方式 |
|---|---|---|
| `scripts/ensure_dependency.py` | 环境与内置能力自检（Python / Pi / PyYAML / 能力表），不联网 | 任意 cwd |
| `scripts/gate.py` | 门禁状态机（评审/测试/报告的流转与强制校验） | 任意 cwd |
| `scripts/review_checklist.py` | 机器评审：结构/frontmatter/触发描述/正文预算/PEP 723/密钥扫描/.env 卫生/提示词工程/引用完整性 | 任意 cwd |
| `scripts/env_utils.py` | `<workdir>/.agents/runtime/.env` 的 list/get/set/missing/ensure-gitignore | 任意 cwd |
| `scripts/gen_test_report.py` | 调内置 benchmark + 评审页生成测试报告 | 任意 cwd（内部以 skill 根为 cwd） |
| `scripts/run_eval.py` | 触发率评估（Pi CLI，真实读取判定） | `cd <skill_dir> && python -m scripts.run_eval` |
| `scripts/run_loop.py` / `scripts/improve_description.py` | eval + description 优化闭环 / 单次优化 | `python -m scripts.run_loop` / `scripts.improve_description` |
| `scripts/generate_report.py` | run_loop 输出转 HTML | `python -m scripts.generate_report` |
| `scripts/aggregate_benchmark.py` | 汇总 grading.json → benchmark.json/md | 由 gen_test_report 调用 |
| `scripts/package_skill.py` / `scripts/quick_validate.py` | 打包 `.skill` / 快速校验 | `python -m scripts.package_skill <target> <输出目录>` |
| `eval-viewer/generate_review.py` | HTML 评审页（`--static`） | 由 gen_test_report 调用 |

## 测试

```bash
python tests/run_tests.py          # cwd = 本目录；98 个用例，纯标准库，默认不调用真实模型
```

覆盖门禁状态机、机器清单正反例、env 读写与 gitignore、环境自检、报告生成（内置工具真实运行）、
Pi CLI 管道（桩可执行文件：stdin 传 prompt、超时杀进程树、输出丢失重试、替身沙箱）、评估聚合、benchmark 统计。

## 目录

```
skill-creator-plus/
├── SKILL.md                      # 主流程与门禁（唯一流程依据）
├── README.md
├── LICENSE-skill-creator.txt     # 并入部分的上游许可（Apache-2.0）
├── scripts/                      # 上表脚本（含 pi_cli.py、utils.py 共享模块）
├── agents/                       # 评审助手：grader / analyzer / comparator
├── assets/eval_review.html       # 触发评估用例评审页模板
├── eval-viewer/                  # generate_review.py + viewer.html
└── references/
    ├── creation-playbook.md      # 原官方 skill-creator 正文：创建/评估/优化 skill 的操作手册
    ├── dependency.md             # 运行环境与内置能力表
    ├── authoring-standards.md    # 被创建 skill 的编写规范（模板/PEP 723/.env/脚本化判定）
    ├── prompt-engineering.md     # 提示词工程规范（五段式/清晰指令/标签分离/防幻觉等）
    ├── review-guide.md           # 评审清单与 95% 置信判据
    ├── testing-guide.md          # 测试层次、workspace 布局、grading.json 格式、触发评估
    ├── gate-pitfalls.md          # 门禁与评估实测坑位
    ├── trigger-effectiveness.md  # 规则触发力：失效断点与自查清单
    ├── windows-encoding.md       # Windows GBK 编码坑
    └── schemas.md                # evals.json / grading.json / benchmark.json 字段
```
