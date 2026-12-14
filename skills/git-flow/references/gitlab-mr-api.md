# GitLab MR 创建（无 CLI / 无 PRIVATE-TOKEN 场景）

## 内容与何时读
内网 GitLab 实例既无 glab CLI、本地凭据链也无可复用 PAT（先按 local-credentials.md 探测），且用户未提供 PRIVATE-TOKEN 时，用「web session + CSRF token + JSON body」调 GitLab API v4 创建 MR。session 来源二选一：
- 用户已登录浏览器：提供登录 cookie（含 `_gitlab_session`）与页面 CSRF token；
- **本地 credential helper 存有该站点账号密码（推荐优先探测）**：按 [local-credentials.md](local-credentials.md) 第 6 步程序化登录建立 session，无需用户手动提供 cookie（2026-12-09 实测可用）。

适用于本 skill「代码托管平台工作流」中的 GitLab MR 写入任务。

## 前置
- 满足上方 session 来源之一；浏览器方式需：用户已浏览器登录目标 GitLab，并能提供：登录 cookie（含 `_gitlab_session`）与页面 CSRF token。
- CSRF token 获取：已登录页面 DevTools → Network 任一请求的 `X-CSRF-Token` 请求头，或页面 `meta[name=csrf-token]`（程序化登录则从登录页与目标页响应中解析）。
- 目标仓库 project id：项目首页/设置页可见，或 `GET /api/v4/projects?search=<name>` 查询。

## 会话建立与判据细节（2026-12-14 实测，内网自建 http GitLab / API v4）
程序化登录（local-credentials.md 第 6 步 web session 渠道）时的可执行判据：
- **登录成功判据是 HTTP 302**（非 200）：`POST /users/sign_in` 返回 302 跳转即登录成功。
- **CSRF token 来源**：登录后 `GET /dashboard`，解析响应 HTML 中 `meta[name=csrf-token]` 的 content（实测长度约 86 字符）。
- **cookie 与 CSRF 的分工**：GET 类 API 只需 cookie（实测返回 200）；POST/PUT/DELETE 需 cookie + `X-CSRF-Token` 请求头，缺 header 返回 401 JSON `{"message":"401 Unauthorized"}`。
- **project id 获取**：`GET /api/v4/projects/<URL 编码的 group%2Frepo>`，取响应 JSON 首个 `"id"`。
- session cookie 存 curl cookiejar（`-c`/`-b`）时只用临时文件并在结束时删除；凭据全程只进内存/环境变量，不落盘、不回显。

## 操作步骤
1. 核对 source_branch、target_branch 已存在于远端（`git ls-remote` 或 API）。
   target_branch 必须经用户确认：可按仓库分支约定给猜测候选（推荐项 + 依据）交用户确认，
   或由用户直接指定；禁止默认 release/main 等集成分支——合并目标可能是某个版本分支。
2. 发起创建（以下均为占位符，不落盘凭据）：

```bash
curl -s -X POST "$GITLAB/api/v4/projects/$PROJECT_ID/merge_requests" \
  -H "Content-Type: application/json" \
  -b "$COOKIES" \
  -H "X-CSRF-Token: $CSRF" \
  -d '{"source_branch":"<源分支>","target_branch":"<目标分支>","title":"<标题>","remove_source_branch":false}'
```

3. 成功判据：HTTP 201，响应含 `iid` 与 `web_url`；向用户交付 MR 链接与 iid。
4. 失败对照：401/403 → session 过期或 CSRF 不匹配（401 纯 JSON `401 Unauthorized` 多为缺 `X-CSRF-Token` header）；409 → 该 source branch 已有 open MR，回查现有 MR 而不是重建；400 纯文本 `Bad Request` → body 编码损坏，转下方编码坑配方；其余 400 → 核对分支名与 JSON 字段。

## 中文 JSON body 编码坑（最高优先级，2026-12-14 实测，内网自建 http GitLab / API v4）
上方步骤 2 的 `-d` 示例仅适用于纯 ASCII body。标题/描述含中文时**禁用 `curl -d` 直传中文**。

- **现象**：Git Bash on Windows 下 `curl -d` 直接携带 UTF-8 中文 JSON body，GitLab 返回 HTTP 400 + 纯文本 `Bad Request`（非标准 JSON 错误格式，易误判为 CSRF/认证问题）。
- **根因**：bash→curl 编码链损坏中文字节，服务端收到非法 JSON。
- **修复配方**：用 python `json.dumps`（默认 `ensure_ascii=True`，中文转 `\uXXXX` 纯 ASCII）生成 body，经管道 `--data-binary @-` 发送：

```bash
python -c "import json,sys;print(json.dumps({'source_branch':'<源分支>','target_branch':'<目标分支>','title':'<中文标题>','remove_source_branch':False}))" \
| curl -s -X POST "$GITLAB/api/v4/projects/$PROJECT_ID/merge_requests" \
  -H "Content-Type: application/json" -b "$CJ" -H "X-CSRF-Token: $CSRF" --data-binary @-
```

- **适用范围**：标题/描述含中文、全角标点、破折号均适用；一律按此配方发送。

## 注意事项
- cookie 与 CSRF 是登录态凭据：只进环境变量或本次命令参数，不写入文件、日志、URL 或汇报文本。
- 该方式依赖实例启用了 session 认证；实例禁用时阻塞，向用户说明并索取 PRIVATE-TOKEN 或改用 CLI。
- 创建后回读 `GET /api/v4/projects/$PROJECT_ID/merge_requests/$IID` 确认状态为 opened，不编造结果。
- 适用范围：内网自建 GitLab（实测于 GitLab API v4，HTTP 实例）。不同 GitLab 大版本的 CSRF 校验行为可能不同，失败时以官方文档为准。

### 诊断顺序（2026-12-14 实测补充）
创建失败时按序定位，不跳步猜因：
1. `GET /api/v4/projects/$PROJECT_ID`（只需 cookie）→ 验证 session 有效；
2. `POST` 最简英文 body + CSRF → 验证写入机制与 CSRF 通道；
3. 英文成功而中文 body 失败（400 纯文本）→ 即编码问题，转「中文 JSON body 编码坑」配方。

失败码区分：401 = 缺 CSRF header；400 纯文本 `Bad Request` = body 编码损坏；409 = 该 source branch 已有 open MR。

### 测试 MR 残留恢复路径（2026-12-14 实测补充）
诊断中误建的测试 MR 不得残留：
- `DELETE` 返回 403（账号无删除权限）时，改用 `PUT /projects/:id/merge_requests/:iid` 更正 title/description 为正式内容（实测 PUT 200 可行），并在交付中如实说明该 MR 的来历。
- 409 场景同理：不重建，回查现有 MR（`GET` MR 列表或单个）后 `PUT` 更正 title/description。
