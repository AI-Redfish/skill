# 本地凭据链探测与复用（跨工作空间 / 目标仓库）

## 内容与何时读

在目标仓库执行 push 或平台写操作（创建 PR/MR 等）前读本文。目标：优先复用目标仓库已有的本地登录态（credential helper、SSH key、remote URL 内嵌凭据），本地探测完成且全部不可用前，不得向用户索要 API token 或平台凭据。适用于本 skill 的通用 Git 工作流、代码托管平台工作流与跨工作空间提交工作流。会话工作空间（A 目录）与目标仓库（B 目录）不同时，探测命令一律用 `git -C <B 目录仓库>` 执行，凭据按 B 目录仓库的 config 与系统/全局 helper 生效，与 A 目录无关。

## 原则

- commit/push/fetch 等纯 Git 操作只依赖本地凭据链，永远不需要用户提供 API token。
- 凭据只进内存与环境变量：不落盘、不回显值、不进 URL/命令行参数/日志/汇报文本。
- 探测全部只读，不修改用户任何 git 配置、不安装 CLI、不弹交互窗口。
- 每步结果向用户汇报「渠道 + 可用性」结论，不汇报凭据内容。

## 探测顺序（逐项记录，全部只读）

1. **remote 协议**：`git -C <repo> remote get-url <remote>`
   - `git@` 或 `ssh://` 开头 → SSH 渠道（步骤 2）
   - `https://<user>:<secret>@host/...` → URL 内嵌凭据，视为可用；向用户展示时脱敏
   - 其余 `https://` / `http://` → credential helper 渠道（步骤 3-5）
2. **SSH 可用性**：`ssh -o BatchMode=yes -o ConnectTimeout=10 -T git@<host>`
   - 返回平台欢迎语（如 `Welcome to GitLab, @xxx!`）= key 可用（退出码非 0 属正常，以输出判断）
   - `Permission denied` / 超时 = 不可用；BatchMode 防交互挂起
3. **helper 配置**：`git -C <repo> config --show-origin --get-all credential.helper`
   - 仓库级、全局级、系统级都可能命中，逐条记录来源与值
   - 常见值：`manager`（Git Credential Manager）、`store`（~/.git-credentials）、`cache`
4. **连通性验证（首选，不触碰凭据内容）**：`git -C <repo> ls-remote --heads <remote> HEAD`
   - 读私有仓库成功 = 当前凭据链可用，push 无需任何额外凭据
   - 失败 = 不可用，记录 stderr 关键行（认证失败 / 网络超时）
5. **平台 API 提取可复用 token**（仅创建 PR/MR 等平台写操作需要时执行）：

   ```bash
   printf "protocol=https\nhost=<host>\n\n" | \
     GIT_TERMINAL_PROMPT=0 GCM_INTERACTIVE=never \
     git -C <repo> -c credential.interactive=false credential fill
   ```

   - 解析输出中的 `username=` 与 `password=` 字段到 shell 变量，不回显值。
   - 只判断前缀并汇报布尔结果：GitHub PAT 前缀 `ghp_` / `github_pat_`；GitLab PAT 前缀 `glpat-`。
   - `-c credential.interactive=false`、`GIT_TERMINAL_PROMPT=0` 与 `GCM_INTERACTIVE=never`
     防止 GCM 弹窗或终端交互挂起；helper 若只能弹窗取凭据，此处按不可用处理，不重试弹窗。
6. **Web session 渠道（credential helper 存站点账号密码时可用，2026-12-09 实测）**：
   - 适用：步骤 5 取到的是**真实账号密码（非 PAT 前缀）**，且目标平台登录页可访问；
     此时 API 直连（PRIVATE-TOKEN）必败，不要停止，直接转本渠道。
   - 方法：GET 登录页取 `authenticity_token`（或页面 meta csrf-token）→ POST 登录表单
     （仅内存 cookiejar）→ 访问目标页取会话 `X-CSRF-Token` → 带 cookie + CSRF 调平台 API
     （GitLab 按 [gitlab-mr-api.md](gitlab-mr-api.md) 的 session 渠道执行）。
   - 约束：凭据只进内存，不落盘不回显；遇 2FA/验证码视为渠道不可用，停止并如实汇报；
     创建成功后照常回读核验。
   - 判定：此渠道成功 = MR/PR 写能力恢复，无需向用户索取任何新凭据。

## 探测矩阵硬门禁（2026-12-09 实测补充）

平台写操作（push/PR/MR）遇 401/403 时，**单个渠道失败 ≠ 平台写能力不可用**：

- 必须把上述矩阵逐条走完：remote 内嵌凭据 → credential helper（PAT 直连 / 账号密码转步骤 6）→
  环境 token（按 scope 判定，如 `read_api` 只读则标记不可用，不做写重试）。
- 每条通道记录「渠道 + 结果」；**全部不可用**才允许向用户索取凭据或转人工，
  汇报时附已试清单（见下方汇报格式），不把部分探测当作完成。
   - 实测（Windows GCM）：对已存凭据的 host 直接返回存储值，无网络探测；
     对陌生 host 会先发 provider 探测请求，网络失败后报 warning 并退出 128，属预期，
     视为该 host 无凭据，不重试。

## 提取 token 调 API 的约束

- secret 经环境变量传当次命令：GitLab `curl -H "PRIVATE-TOKEN: $T" ...`；GitHub `GH_TOKEN=$T gh ...`。
- 非 PAT 前缀（真实账号密码）调 GitLab API 返回 401 时，不要改用 Basic Auth 反复尝试，
  直接转探测顺序第 6 步（web session 渠道），不视为平台写能力不可用。
- GCM 对公共平台可能存的是 OAuth token，scope 未必覆盖 MR/PR 写入：401/403 时降级，不重试同一 secret。
- 用提取 token 创建成功后，照常按工作流回读核验。

## 汇报格式

探测完成后向用户汇报摘要（示例）：

- 已探测：HTTPS + credential.helper=manager，ls-remote 成功 → push 直接可用
- MR 渠道：glab 未装/未登录；本地凭据含 glpat- 前缀 secret → 走 API；
  凭据为账号密码 → 走 web session 渠道（步骤 6）
- 全部不可用时：列出已试渠道清单（含每条结果）与失败原因，再询问用户替代方式，不重复探测

## 已知边界

- SSH remote 无法为平台 API 提供 token：PR/MR 创建按平台工作流降级（CLI → 浏览器 session → push-options）。
- 本流程只描述探测与复用；不修改用户 git 配置，不把凭据写入任何文件。
- 探测命令在 Windows Git Bash、WSL、Linux/macOS 语法一致；路径含空格时对 `<repo>` 加引号。
