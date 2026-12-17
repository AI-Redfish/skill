# 批量同步当前分支 — sync_repositories.py 使用指南

按仓库把当前检出的分支安全快进（fast-forward）到指定远端同名分支的最新提交，
可选保留本地未暂存修改。适用「再 pull 一下」「保留本地修改后拉取最新代码」
「分支落后远端但工作区有修改」「检查是否与 origin 同名分支一致」等场景。

## 何时使用 / 不使用

| 使用 | 不使用 |
|---|---|
| 多个仓库当前分支落后远端，需要更新 | 需要切换分支（脚本不切分支） |
| 工作区有修改，需要保留后更新 | 需要 merge / rebase / reset / 强推 |
| 只想检查与远端的一致性（--dry-run） | 需要 push、创建 PR/MR（走其他工作流） |

## 调用方式

```bash
# 一致性检查（只读，不改任何文件）
python3 <skill_dir>/scripts/sync_repositories.py \
  --repo <仓库> [--repo <仓库2> ...] \
  --branch <分支名> --remote origin --dry-run

# 实际同步并保留本地修改
python3 <skill_dir>/scripts/sync_repositories.py \
  --repo <仓库1> --repo <仓库2> \
  --branch <分支名> --remote origin --preserve-local \
  --runtime-workspace <运行时工作空间>
```

| 参数 | 说明 |
|---|---|
| `--repo` | 目标仓库路径，可重复传多个；逐仓库独立返回结果 |
| `--branch` | 必填；当前分支必须等于它，否则停止（不自动切换） |
| `--remote` | 默认 `origin` |
| `--preserve-local` | 保留本地未暂存修改（伪修改自动变干净；真实修改备份后还原） |
| `--runtime-workspace` | 备份根目录所在工作空间；不得位于 skill 目录或任何目标仓库内部 |
| `--dry-run` | 只检查与输出计划，不修改任何文件 |
| `--timeout` | 单条 git 命令超时秒数（默认 300） |

退出码：`0` 全部成功；`1` 存在仓库失败/停止；`2` 参数错误。
JSON 输出到 stdout（`status/data/error`），进度日志到 stderr。

## 执行流程（每仓库）

1. 前置检查：Git 仓库、无进行中的 merge/rebase、remote 存在、当前分支 == `--branch`
2. `git ls-remote <remote> refs/heads/<branch>` 查询远端服务器真实分支（不依赖本地过期的 origin 引用）；远端无同名分支 → `REMOTE_BRANCH_NOT_FOUND`
3. 精确 refspec fetch：`git fetch <remote> refs/heads/<branch>:refs/remotes/<remote>/<branch>`，只更新目标分支的远端跟踪引用，不碰其他分支
4. 核对 fetch 结果与 ls-remote 一致，计算 ahead/behind
5. 本地领先 / 分叉 / 暂存区修改 / unmerged / 子模块 / 符号链接 / 类型变化 / 未跟踪冲突 → 停止
6. 需要备份时先字节级备份，再把重叠修改恢复到 HEAD，`git merge --ff-only <远端提交>`
7. 字节级还原备份并复算 SHA-256
8. 同步后验证：当前分支不变、HEAD == 远端、ahead/behind 0/0、提交树一致、本地修改列表符合预期；任一不满足 → `VERIFY_FAILED`

## 停止码表

| 错误码 | 现场与处理 |
|---|---|
| `NOT_A_GIT_REPO` | 路径不是 Git 仓库 |
| `MID_MERGE_STATE` / `MID_REBASE_STATE` | 仓库有未完成的 merge/rebase，先人工处理 |
| `REMOTE_NOT_FOUND` | remote 不存在，核对名称 |
| `BRANCH_MISMATCH` | 当前分支 ≠ `--branch`；人工确认后切换，脚本不代切 |
| `REMOTE_BRANCH_NOT_FOUND` | 远端无同名分支；核对分支名或先推送 |
| `LS_REMOTE_FAILED` / `FETCH_FAILED` | 网络/凭据问题；读 hint 中的 git 原始报错 |
| `UNCLEAR_REFS` | fetch 结果与远端不一致（远端历史可能被改写）；人工核对 |
| `LOCAL_AHEAD` | 本地领先（无落后）；确认是否需要 push，不覆盖本地提交 |
| `DIVERGED` | 本地与远端分叉；人工决定 merge/rebase 方式 |
| `STAGED_CHANGES` | 暂存区有修改；先提交或人工处理 |
| `UNMERGED_INDEX` | index 有未合并条目；先解决冲突 |
| `UNTRACKED_CONFLICT` | 未跟踪文件/目录将被远端同名新增路径覆盖 |
| `UNSAFE_SUBMODULE` / `UNSAFE_SYMLINK` / `UNSAFE_TYPECHANGE` | 子模块/符号链接/类型变化无法安全处理 |
| `MODIFY_DELETE_CONFLICT` / `DELETE_MODIFY_CONFLICT` | 一方修改一方删除，需人工确认 |
| `DIRTY_WORKTREE` | 工作区不干净且未加 `--preserve-local` |
| `RUNTIME_WORKSPACE_REQUIRED` / `RUNTIME_WORKSPACE_INVALID` | 备份需要工作空间 / 位置不安全（skill 目录内或仓库内） |
| `BACKUP_FAILED` / `CHECKOUT_FAILED` / `MERGE_FAILED` / `RESTORE_FAILED` / `VERIFY_FAILED` | 执行失败；已尽量还原备份并保留现场，读 hint |

## 本地修改分类决策表（--preserve-local）

| 现场 | 处理 |
|---|---|
| 工作区内容 == 远端目标 Blob | 伪修改（本地 HEAD 过旧导致显示为修改）：备份 → 恢复到 HEAD → ff → 自动变干净，不误报冲突 |
| 工作区内容 != 远端目标 Blob | 真实修改：备份 → 恢复到 HEAD → ff → 字节级还原，SHA-256 复算一致 |
| 与远端无关的本地修改 | 不备份不触碰，ff 后原样保留 |
| 干净工作区 | 直接 ff |
| 本地删除且远端也删除 | 直接同步，删除保留，无需备份 |
| 暂存区 / unmerged / 子模块 / 符号链接 / 类型变化 / 未跟踪冲突 / 删除修改交叉 | 停止报告 |
| 未加 `--preserve-local` 且工作区不干净 | 停止并提示；已最新（behind=0）时不修改任何东西，直接返回 up-to-date |

## 备份与失败恢复

- 备份目录：`<runtime-workspace>/.agents/out/YYYYMMDD/git-flow/<repo-name>/`
- 文件名唯一（相对路径清洗 + 时间戳 + 序号），绝不覆盖既有文件
- manifest（`backup-manifest*.json`）记录：原始路径、字节大小、SHA-256、kind（real-mod/pseudo-mod）；还原后复算 SHA-256 并回填
- 还原为字节级复制，不做任何编码/换行转换
- 任一步失败：尽量还原已备份文件、保留现场、按仓库逐项报告；不自动重试，重试需用户确认

## 结果 JSON（每仓库）

必备字段：`repo / branch / remote / before_head / remote_head / after_head / ahead / behind / committed_tree_equal / worktree_status / changed_files / backup_files / action / success / error`。
附加字段：`staged_files / untracked_files / preserved_files / pseudo_mod_files / restored_files / expected_modified_files / local_mods_as_expected / backup_dir / dry_run`。
`worktree_status` 为原始 porcelain 行列表，保留前导空格。

## 实战坑

1. **porcelain 前导空格**：`git status --porcelain` 每行前 2 字符是 XY 状态码，
   第 3 字符是空格分隔。对整行 `strip()` 会把 ` M file`（仅工作区修改）错判成
   异常状态。解析必须按固定列位取值。
2. **普通 git pull 的副作用**：不带 refspec 的 pull 会更新所有配置的远端跟踪分支，
   产生与目标分支无关的输出。同步只用精确 refspec fetch + `merge --ff-only`。
3. **过期 origin 引用**：本地 `origin/<branch>` 可能过旧，判断远端状态必须先
   ls-remote 或精确 fetch，再核对。
4. **伪修改的原理**：本地文件内容已等于远端目标版本时，Git 因本地 HEAD 较旧仍
   显示为本地修改。恢复到 HEAD → ff 后自动变干净，无需人工干预。
5. **二进制文件**：备份/还原为字节级复制，二进制文件可安全处理；只有子模块、
   符号链接、类型变化才停止。

## 不用脚本时的手动回退流程（等价命令，人工逐步执行）

```bash
git -C <repo> ls-remote <remote> refs/heads/<branch>
git -C <repo> fetch <remote> refs/heads/<branch>:refs/remotes/<remote>/<branch>
git -C <repo> rev-list --left-right --count HEAD...<remote>/<branch>   # 确认只落后不领先
cp <要保留的文件> <备份位置>
git -C <repo> checkout HEAD -- <与远端重叠的修改文件>
git -C <repo> merge --ff-only <remote>/<branch>
cp <备份位置>/<文件> <原路径>                                          # 还原本地修改
git -C <repo> status --porcelain                                      # 核对最终现场
```
