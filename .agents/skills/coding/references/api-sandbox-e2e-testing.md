# API 沙箱端到端自测模式（进程内 TestClient）

> 内容：不起真实服务、不碰真实数据，对后端 API 做全链路端到端自测的通用模式。
> 何时读：后端新增/修改接口需要验证 HTTP 全链路（路由 → 鉴权 → handler → 落盘），但单元测试没覆盖 HTTP 层，或起真实服务有副作用时。
> 适用范围：通用模式，FastAPI 项目直接可用，其他框架替换等价测试客户端；文末「AgentR 具体参数」仅适用 AgentR 仓库。
> 来源：2026-11-28 AgentR「专家库 → 项目工作空间」第 1 步端到端自测（66 项检查，发现并修复相对路径 clone 缺陷）。

## 1. 四层通用模式

1. **进程内打真实栈**：用框架测试客户端（FastAPI 用 `fastapi.testclient.TestClient(app)`，需 httpx）导入真实应用对象，覆盖路由、鉴权、序列化全链路；不占端口、不起子进程。
2. **沙箱隔离数据**：临时目录当数据根，通过环境变量或配置文件把应用指过去（临时 `config.json` 写法与线上一致，保真度更高）；`TemporaryDirectory(ignore_cleanup_errors=True)` 兜底 Windows 只读文件清理。
3. **只 mock 外部边界**：远端网络（git 克隆、HTTP 拉取）mock 掉保证确定性；本地逻辑（文件、git init、数据库）全真执行——缺陷往往在本地路径解析这类「以为简单」的环节。
4. **全链路断言清单**：
   - 磁盘状态：目录/文件落盘、git 提交存在、应排除项不存在；
   - 持久化登记：读回存储文件核对字段与数量；
   - 错误分支：每类 400/403/404 各打一发，验状态码 + 错误消息关键词；
   - 鉴权：非法 Host/Origin 至少验一例拒绝。

## 2. 常见坑

1. TestClient 默认 Host 是 `testserver`，服务端有 Host/Origin 白名单时必须显式覆盖请求头，否则全部 403。
2. 脚本自注入 `sys.path` 时核对 `parents[N]` 层级——脚本放临时/子目录时极易指错，报 `ModuleNotFoundError: No module named 'app'` 先查这个。
3. 应用内同步 handler（`def` 非 `async def`）跑在线程池，handler 里 `asyncio.run(...)` 可用；若 handler 是 async 则不能直接 `asyncio.run`。
4. 用例间用「先删盘再删登记 / 只删登记」各验一遍，能同时覆盖删除语义与 stale 路径分支。

## 3. AgentR 具体参数（仅适用 AgentR 仓库）

- 解释器：`<仓库根>/.runtime/python/venv/Scripts/python.exe`（无 pytest，脚本化执行；详见 `python-runtime-and-tests.md`）。
- 应用导入：`sys.path` 加 `python/` 目录后 `from app.main import app`。
- 鉴权头：`{"host": "127.0.0.1:<端口>", "origin": "http://127.0.0.1:<端口>"}`；网关转发头（`x-forwarded-host`）另有同源校验分支。
- 沙箱指向：`AGENTR_CONFIG_PATH` 指临时 config.json（内含 `dataDir`），`AGENTR_DATA_DIR` 兜底；workspace 登记写 `<dataDir>/local-state/workspace.json` 的 `meta.workspaces[]`，专家路径可为绝对或相对 `agentspace/`。
- 脚本产物：一次性自测脚本放 `tmp/`（不入 git），跑完删除。
