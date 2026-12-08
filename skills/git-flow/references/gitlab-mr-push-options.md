# GitLab MR Push Options

## 内容与何时读

无可用 `glab`、GitLab API token（含按 local-credentials.md 从本地凭据链提取的 PAT）或浏览器 session，但仓库已有 git-over-HTTP 推送凭据时，使用本参考通过普通 `git push` 请求创建 MR。适用于 GitLab；其他平台不支持此工作流。

## 前提

- 已确认仓库、remote、当前 source 分支、目标分支、标题、描述和 push 授权。
- 本地 Git 已配置可用的 remote 凭据。脚本不读取、保存或输出凭据。
- GitLab 服务端启用了 receive push options，且用户有创建 MR 和推送分支的权限。
- 当前工作区干净；当前分支必须与 source 相同；目标分支必须已存在于 remote。
- Source 与 target 必须不同。Source 可以是新分支；已有 source 必须能由本地 HEAD 快进更新。

Git Credential Manager 中的 git-over-HTTP 凭据不一定是 API token。API 返回 401 时，不要把账号密码尝试为 Bearer 或 PRIVATE-TOKEN，也不要从 Git credential store 读取或回显凭据。

## 调用

从任意目录调用脚本，示例值需替换为本次已确认参数：

```bash
python .agents/skills/git-flow/scripts/gitlab_mr_push.py \
  --repo "D:/work/project" \
  --remote origin \
  --source "feature/example" \
  --target "dev/example" \
  --title "fix: example" \
  --description "Short description and verified test result."
```

描述中的换行和制表符会折叠为空格。不要在参数中放凭据。脚本使用参数数组启动 Git，不经过 shell 拼接。

## 执行与结果

脚本只执行普通非强制 push，并附带以下 GitLab push options：

- `merge_request.create`
- `merge_request.target=<target>`
- `merge_request.title=<title>`
- `merge_request.description=<description>`

成功后脚本核对 remote source SHA 与本地 HEAD，并打印服务端输出中的 MR URL/IID（若服务端提供）。URL/IID 表明 push 响应报告了 MR；它不等同于 API 回读。需要核验 state、source/target、审批或流水线状态时，使用已登录的 GitLab UI/API 回读。

## 停止条件与故障处理

- Remote source 已与本地 HEAD 相同：脚本停止，不执行 push。Git 对无更新的分支不会发送 push options。不要为触发 options 删除再重建远端分支，也不要 force push。使用已登录 GitLab UI/API 创建或核验 MR。
- Remote source 落后于本地 HEAD：只允许 fast-forward 更新；历史分叉时停止。
- 当前分支不匹配、工作区不干净、目标分支不存在或分支名无效：停止并先核对现场。
- Push 被拒绝或服务端不支持 push options：脚本报告失败，不自动重试。检查服务端配置、分支保护和权限。
- Push 成功但未出现 MR URL/IID：脚本报告结果不完整并停止；先在 GitLab 检查是否已有 MR，不要盲目重试写操作。

GitLab 版本、push-options 配置、项目权限和分支保护会影响结果。应把成功限制在实际服务端响应，不推断其他实例行为。

## 脚本接口

位置：`../scripts/gitlab_mr_push.py`

退出码：`0` 表示 push、SHA 核验及 MR URL/IID 回显成功；`2` 为输入或现场校验失败；`3` 为 Git 只读检查失败；`4` 表示 source 无新提交；`5` 表示 push 失败；`6` 表示 push 后 SHA 或 MR 回显核验不完整。
