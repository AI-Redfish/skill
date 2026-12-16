# Python 项目测试运行时定位与自测执行

> 内容：跑 Python 项目测试前如何定位正确的解释器与运行方式，避免「系统 Python 缺项目依赖」的无效排查。
> 何时读：Python 项目执行测试/自测时报 `ModuleNotFoundError`，或不确定该用哪个解释器、哪个测试框架时。
> 适用范围：通用方法；文末「AgentR 项目具体事实」仅适用 AgentR 仓库。
> 来源：2026-11-28 AgentR「专家库 → 项目工作空间」第 1 步验证期间确认（系统 Python 与项目 venv 依赖不一致导致测试无法导入）。

## 1. 通用定位步骤

1. 先找项目专用运行时，再跑测试。优先级：
   - 仓库启动/环境脚本（如 `scripts/*env*.ps1`、`manage-*.ps1`、Makefile、`pnpm <name>:setup` 类命令）中声明的 venv 路径；
   - 仓库内 `.venv/`、`venv/`、`.runtime/python/venv/` 等目录；
   - `requirements*.txt` / `pyproject.toml` 所在目录的 README 或贡献说明。
2. 用该解释器先验证关键依赖，再跑测试：`<venv-python> -c "import <关键包>"`。
3. 解释器缺测试框架时的降级顺序：`pytest` 不可用 → 用 `python -m unittest tests.<模块>`（unittest 是标准库，必然可用）。
4. 注意工作目录：包结构为 `app/...` + `tests/...` 时，测试常需在包父目录（如 `python/`）下运行，靠 `sys.path` 或包导入解析；`pytest` 收集失败与 `unittest` 模块路径写法（`tests.test_xxx` 而非文件路径）是两种常见坑。
5. 系统全局 Python（conda/anaconda 等）往往缺项目私有依赖；测试跑不起来先换解释器，不要先装依赖到全局环境。

## 2. AgentR 项目具体事实（仅适用 AgentR 仓库）

- 唯一可用解释器：`<仓库根>/.runtime/python/venv/Scripts/python.exe`；路径由 `scripts/python-env.ps1` 定义，缺失时用 `pnpm python:setup` 准备。
- 该 venv **没有 pytest**：统一用 `python -m unittest tests.<模块名>`，在 `python/` 目录下运行。
- 系统 anaconda Python 缺 `acp` 依赖（`app/modules/acp/registry.py` 顶层导入），用它跑任何 acp 相关测试都会收集失败。
- 验证命令示例（在 `python/` 下）：

```text
../.runtime/python/venv/Scripts/python.exe -m unittest tests.test_acp_projects
```
