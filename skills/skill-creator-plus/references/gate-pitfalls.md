# 门禁与评估实操坑位（gate & eval pitfalls）

> 内容：走 skill-creator-plus 门禁流程与触发评估时的 9 个实测坑位（参数必填、包方式脚本的 cwd、
> eval-set 格式差异、触发评估全 0、候选描述不生效、子进程 stdout 为 None、元技能评估的自我复制、
> 共享配额、工具链）及降级处理路径。
> 何时读：运行 gate.py / gen_test_report.py / run_eval.py 遇参数报错、
> `No module named scripts`、`TypeError: string indices`、触发率全 0、
> `'NoneType' object has no attribute …`、大量 429 时；或每次准备触发评估前。
> 来源：2026-11-29 qa-testing v2.1.0 优化会话实测（Windows 11 + Python 3.12 + uv）。

## 1. gate.py 子命令必带 `--workspace`

- 现象：`clarify-pass` 等子命令报 `error: the following arguments are required: --workspace`。
- 原因：`--workspace` 是每个子命令的必填参数，`gate.py init` 时传过不代表后续记住。
- 处理：每次调用都带全
  `--workspace <workdir>/.agents/out/YYYYMMDD/<skill-name>-workspace`（状态文件 `gate-state.json` 所在目录）。

## 2. `-m scripts.xxx` 报 `No module named scripts`（2.0.0 起脚本内置）

- 现象：`python -m scripts.run_eval` / `scripts.aggregate_benchmark` / `scripts.package_skill` 报找不到模块。
- 原因：这些脚本以 `scripts.` 包方式互导（`from scripts.utils import …`），Python 只在 cwd 为 skill 根目录时
  才能找到 `scripts` 包。
- 处理：先 `cd <skill_dir>` 再 `python -m scripts.<name>`；`gen_test_report.py` 内部已把子进程 cwd 固定为
  skill 根；独立入口 `eval-viewer/generate_review.py` 任意 cwd。
- 历史：1.4.x 时代这里是「未找到 skill-creator 依赖 → 加 `--dep`」；2.0.0 起不再有外部依赖与 `--dep`。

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

## 7. 评估「元技能」时沙箱里的 agent 自己跑起了评估

- 现象（2026-11-30 实测）：用 `run_eval.py` 评估 skill-creator-plus 时，查询里有「改完验证一下触发率」
  「出一份测试报告」这类话；被测 agent 加载 SKILL.md 后**照着流程真的执行**——在临时项目里再起
  `run_eval`/进程池、建 workspace、克隆依赖。后果：共享配额被吃光（429 风暴）、评估 worker 被连累
  （`BrokenProcessPool`）、父进程结束后留下孤儿进程继续新建沙箱。
- 原因：触发评估只需要 agent 能打开 SKILL.md，却给了它完整的 bash/write。
- 现状：`run_eval.py` 保留常规工具，但在沙箱 PATH 最前面放一排**快速失败的替身**
  （python / python3 / py / pip / uv / git / npx / npm，Windows 下同时提供 `.cmd` 与无扩展名 sh 两种形式）。
  agent 照常读写文件，一旦想跑评估/克隆/装包就得到明确拒绝，只能在文本里回答。
- 为什么不用只读工具集（`--tools read,grep,find,ls`）：实测它**不是行为中性的**——不能动手的 agent
  遇到「帮我写个脚本」会去翻 skill（负向误触发 0/5 → 1/3），遇到 skill 相关任务更愿意读 skill
  （边界正向 2/5 → 3/3），系统性抬高触发率、移动工作点。
- 仍需注意：替身只拦按名字解析的命令（写绝对路径仍可绕过）。端到端测试（要让 skill 真正执行脚本）
  必须给完整工具——一次只跑一个用例并盯住；跑完后清理命令行含 `skill-creator-eval-` / 沙箱目录的
  残留进程。为元技能设计触发评估查询时，宁可写「请说明你会怎么做」而不是「请执行」。

## 8. 触发评估大量 429 / 样本流失（共享配额）

- 现象：stderr 连续 `Warning: run did not complete … 429 {"code":"1302","message":"Rate limit reached for requests"}`；
  结果里多条查询 `errors` 很大，负向查询 `runs=0` 被判「不通过（无数据）」。
- 原因：provider 的请求速率额度由本机**所有会话共享**（其他 pi 会话、其他评估同时在跑）；
  3 并发在高峰期几乎必 429（2026-11-30 实测：3 并发 18 次里 8 次 429，2 并发 24 次全部完成）。
- 处理：`--num-workers 2`；每查询 `--runs-per-query 5` 以抵消损耗；看 `errors` / `error_details` 而不是只看 pass；
  高峰期改期再跑。不要把未完成当成「未触发」——脚本已把它们排除在分母外，无已完成样本的查询不会通过。

## 9. 工具链坑位（2026-11-30 实测）

- **DETACHED 启动 MSYS bash 不执行脚本**：无控制台的后台任务用原生 python（如 `.agents/runtime/bg/launch.py` /
  `queue.py`），不要用 `bash script.sh`。
- **经 shell heredoc 生成含反斜杠的代码会被吃掉转义**（`\n` 变真换行、`\\` 变 `\`），写出语法错误的脚本/正则：
  含反斜杠的内容一律用编辑/写文件工具落盘，再 `python -c "import ast; ast.parse(open(f, encoding='utf-8').read())"` 自检。
- **`unittest.TestCase` 子类不要定义 `run()`**：会覆盖 `TestCase.run`；Python 3.12 的 `__call__` 动态分派到它，
  测试**空跑通过**（断言根本没执行）。辅助方法换个名字（如 `eval_with`）。
- **测试里的睡眠值不要等于超时值**：父进程超时与子进程醒来存在竞争，结果时对时错；拉开差距（如超时 5s、睡 60s）。
- **被中止的后台队列不会执行 finally**：沙箱/临时目录残留在沙箱根目录（旧版落在系统 TEMP）。清理时**绝不要用全局通配**：
  2026-12-01 一次 `rm -rf $TEMP/skill-creator-eval-*` 扫到了另一个正在运行的评估的两个在途沙箱（替身目录被删、skill 目录半删）。
  正确做法：评估沙箱默认在 `<运行时工作空间>/.agents/out/YYYYMMDD/skill-creator-plus/eval-sandboxes/`（`run_eval.py --workdir` 指定工作空间；`SKILL_EVAL_SANDBOX_ROOT` 可覆盖；不退回系统 TEMP），
  清理只针对该根目录，且先确认没有评估在跑。
