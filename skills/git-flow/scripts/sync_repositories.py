#!/usr/bin/env python3
"""sync_repositories.py — 批量安全同步多仓库当前分支到指定远端同名分支。

用途:
  对一个或多个仓库，将当前检出的分支快进（fast-forward）同步到
  <remote>/<branch> 的最新提交；可选保留本地未暂存修改（--preserve-local）。
  任何有风险的现场（分支不匹配、本地领先、分叉、暂存区修改、unmerged、
  子模块/符号链接、未跟踪冲突）一律停止并报告，绝不自动 merge/rebase/reset。

安全边界（内嵌，与 SKILL.md 一致）:
  - 只允许 fast-forward（git merge --ff-only）
  - 禁止 reset --hard / clean -fd / force push / 自动 stash / 自动提交 / 自动切换分支
  - 用 ls-remote 查询远端服务器真实 refs/heads/<branch>，不依赖本地过期的 origin/<branch>
  - 用精确 refspec fetch 指定远端分支，不更新无关远端跟踪分支
  - 解析 git status --porcelain 按固定列位取值，禁止 strip() 整行（前导空格是状态的一部分）

本地修改分类（--preserve-local 时）:
  - 工作区内容 == 远端目标 Blob：伪修改（HEAD 过旧导致），恢复到 HEAD → ff → 自动变干净
  - 工作区内容 != 远端目标 Blob：备份原文件 → 恢复到 HEAD → ff → 字节级还原并复算 SHA-256
  - 与远端无关的本地修改：不备份不触碰，ff 后原样保留
  - 暂存区修改 / unmerged / 子模块 / 符号链接 / 类型变化 / 未跟踪冲突：停止

用法:
  python3 sync_repositories.py --repo <路径> [--repo <路径> ...] --branch <分支名>
      [--remote origin] [--preserve-local] [--runtime-workspace <工作空间>]
      [--dry-run] [--timeout 300]

依赖: Python 3.9+ 纯标准库；git >= 2.20。
退出码: 0=全部成功  1=存在仓库失败/停止  2=参数或用法错误
输出: JSON 到 stdout（status/data/error），进度日志到 stderr。
备份: <runtime-workspace>/.agents/out/YYYYMMDD/git-flow/<repo-name>/（文件名唯一，不覆盖既有文件，
      manifest 记录原始路径/字节大小/SHA-256；还原后复算并回填 manifest）
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_NAME = "sync_repositories"
SKILL_DIR = Path(__file__).resolve().parent.parent  # 本脚本所在 skill 目录（用于备份位置守卫）

# porcelain v1 工作区列（Y）中代表"未暂存修改/删除/类型变化"的字符
WORKTREE_DIRTY_CHARS = {"M", "D", "T"}


def log(msg: str) -> None:
    print(f"[{SCRIPT_NAME}] {msg}", file=sys.stderr)


def run_git(args: list, cwd: str, timeout: int) -> tuple:
    """执行 git 命令，返回 (退出码, stdout, stderr)。网络命令不弹凭据提示。"""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"  # 凭据缺失时快速失败，不挂起等待输入
    try:
        proc = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, env=env,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"git 命令超时（>{timeout}s）: {' '.join(args[:3])} ..."
    except FileNotFoundError:
        return 127, "", "git 命令不可用：请确认 git 已安装并在 PATH 中"
    except OSError as exc:  # 目录无效等执行环境问题，不向上抛
        return 126, "", f"git 无法在 {cwd} 执行: {exc}"


# ---------------------------------------------------------------------------
# porcelain 解析（关键：保留前导空格，按固定列位取值，禁止整行 strip()）
# ---------------------------------------------------------------------------

def unquote_git_path(text: str) -> str:
    """git 对含非 ASCII/特殊字符的路径输出 C 风格引号串，还原为原始路径。"""
    if not (text.startswith('"') and text.endswith('"') and len(text) >= 2):
        return text
    body = text[1:-1]
    out = bytearray()
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt in "01234567":  # 八进制转义：最多 3 位
                j = i + 1
                digits = ""
                while j < len(body) and len(digits) < 3 and body[j] in "01234567":
                    digits += body[j]
                    j += 1
                out.append(int(digits, 8) & 0xFF)
                i = j
                continue
            mapping = {"t": 9, "n": 10, "r": 13, '"': 34, "\\": 92,
                       "a": 7, "b": 8, "f": 12, "v": 11}
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
            out.extend(nxt.encode("utf-8"))
            i += 2
            continue
        out.extend(ch.encode("utf-8"))
        i += 1
    return out.decode("utf-8", errors="replace")


def parse_porcelain_line(line: str) -> dict:
    """解析 git status --porcelain v1 单行。

    格式：前 2 字符 = XY 状态码，第 3 字符 = 空格分隔，其后 = 路径（重命名为 "old -> new"）。
    前导空格是状态的一部分（如 " M" 表示仅工作区修改），绝不能对整行 strip()。
    """
    if len(line) < 4:  # 最短合法行：XY + 空格 + ≥1 字符路径
        return {"xy": "", "x": "", "y": "", "path": "", "raw": line}
    xy = line[0:2]           # 固定列位取 XY，不做 strip()
    rest = line[2:]
    path = rest[1:] if rest.startswith(" ") else rest
    path = unquote_git_path(path)
    if " -> " in path:       # 重命名条目取新路径
        path = path.split(" -> ", 1)[1]
    return {"xy": xy, "x": xy[0], "y": xy[1], "path": path, "raw": line}


def parse_porcelain(output: str) -> list:
    """解析完整 porcelain 输出。逐行处理，保留每行原始内容。"""
    return [parse_porcelain_line(line) for line in output.splitlines() if line]


# ---------------------------------------------------------------------------
# 备份 / 还原
# ---------------------------------------------------------------------------

def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sanitize_name(name: str) -> str:
    """路径成分清洗：保留字母数字、-、_、.，其余替换为 _。"""
    return "".join(c if (c.isalnum() or c in "-_.") else "_" for c in name) or "repo"


def unique_path(directory: Path, stem: str, suffix: str) -> Path:
    """目录内取不冲突的唯一路径；已存在则递增序号，绝不覆盖已有文件。"""
    seq = 0
    while True:
        candidate = directory / f"{stem}{suffix}" if seq == 0 else directory / f"{stem}_{seq}{suffix}"
        if not candidate.exists():
            return candidate
        seq += 1


def backup_worktree_file(repo_root: Path, backup_dir: Path, rel_path: str,
                         kind: str, stamp: str) -> dict:
    """字节级备份单个工作区文件，返回备份记录（原始路径/字节大小/SHA-256）。"""
    src = repo_root / rel_path
    safe_rel = sanitize_name(rel_path.replace("/", "__").replace("\\", "__"))
    target = unique_path(backup_dir, f"{safe_rel}__{stamp}", ".bak")
    size = src.stat().st_size
    digest = sha256_file(str(src))
    shutil.copy2(str(src), str(target))  # 字节级复制，不做任何编码/换行转换
    if sha256_file(str(target)) != digest:
        raise IOError(f"备份文件校验不一致: {rel_path}")
    return {
        "original_path": rel_path,
        "backup_path": str(target),
        "size_bytes": size,
        "sha256": digest,
        "kind": kind,
        "restored": False,
        "restored_sha256": None,
        "sha256_match": None,
    }


def restore_backup(repo_root: Path, record: dict) -> None:
    """把备份字节还原到工作区原路径，并复算 SHA-256 写回记录。"""
    shutil.copy2(record["backup_path"], str(repo_root / record["original_path"]))  # 字节级还原
    record["restored"] = True
    record["restored_sha256"] = sha256_file(str(repo_root / record["original_path"]))
    record["sha256_match"] = record["restored_sha256"] == record["sha256"]


# ---------------------------------------------------------------------------
# 备份目录位置守卫
# ---------------------------------------------------------------------------

def compute_backup_dir(runtime_ws: str, repo_root: Path) -> Path:
    today = datetime.date.today().strftime("%Y%m%d")
    return (Path(runtime_ws).expanduser() / ".agents" / "out" / today
            / "git-flow" / sanitize_name(repo_root.name)).resolve()


def validate_backup_location(runtime_ws: str, repo_roots: list) -> str | None:
    """校验备份根目录位置安全；返回错误说明，None 表示通过。

    规则：不得位于 skill 目录内部；不得位于任何目标仓库内部（备份会污染仓库状态）。
    runtime-workspace 是仓库的祖先目录是允许的（备份目录落在仓库外部）。
    """
    ws = Path(runtime_ws).expanduser().resolve()
    if SKILL_DIR == ws or SKILL_DIR in ws.parents:
        return f"--runtime-workspace 不能位于 skill 目录内部（{SKILL_DIR}）"
    for root in repo_roots:
        if ws == root or root in ws.parents:
            return (f"--runtime-workspace（{ws}）位于仓库（{root}）内部，"
                    "备份会污染仓库状态；请选择仓库外部的工作空间目录")
    return None


# ---------------------------------------------------------------------------
# 本地修改安全分类
# ---------------------------------------------------------------------------

def classify_local_changes(repo: str, entries: list, changed_paths: list,
                           added_paths: set, target_ref: str, timeout: int) -> tuple:
    """对本地修改做安全分类。

    返回 (停止错误 dict | None, 分类 dict | None)。
    分类字段:
      staged / unstaged_mods / untracked / preserved_mods
      pseudo_mods: 工作区内容==远端目标 Blob（ff 后自动变干净，无需还原）
      real_mods:   工作区内容!=远端目标 Blob（需备份+还原）
      safe_deletes: 本地已删除且远端也删除（无需处理）
      backups_needed: 需要备份的路径（real_mods + pseudo_mods）
    """
    cls = {
        "staged": [], "unstaged_mods": [], "untracked": [],
        "pseudo_mods": [], "real_mods": [], "safe_deletes": [],
        "preserved_mods": [], "backups_needed": [],
    }
    changed_set = set(changed_paths)
    unstaged = {}
    for e in entries:
        xy, path = e["xy"], e["path"]
        if xy == "??":
            cls["untracked"].append(path)
            continue
        if "U" in xy or xy in ("DD", "AA"):
            return {"code": "UNMERGED_INDEX",
                    "message": f"存在未合并冲突状态（{xy} {path}），请先解决冲突"}, None
        if e["x"] not in (" ", "?"):
            cls["staged"].append(f"{xy} {path}")
            continue
        if e["y"] in WORKTREE_DIRTY_CHARS:
            # 子模块（gitlink，mode 160000）无法安全处理
            rc, out, _ = run_git(["ls-files", "--stage", "--", path], repo, timeout)
            if rc == 0 and any(l.startswith("160000") for l in out.splitlines()):
                return {"code": "UNSAFE_SUBMODULE",
                        "message": f"修改涉及子模块条目，无法安全处理: {path}"}, None
            unstaged[path] = e["y"]
    cls["unstaged_mods"] = [{"path": p, "state": s} for p, s in unstaged.items()]

    # 未跟踪文件/目录与远端新增路径冲突
    for untracked in cls["untracked"]:
        if untracked.endswith("/"):
            if any(p.startswith(untracked) for p in added_paths):
                return {"code": "UNTRACKED_CONFLICT",
                        "message": f"未跟踪目录 {untracked} 与远端新增路径冲突"}, None
        elif untracked in added_paths:
            return {"code": "UNTRACKED_CONFLICT",
                    "message": f"未跟踪文件 {untracked} 将被远端同名新增文件覆盖"}, None
        elif any(p.startswith(untracked + "/") for p in added_paths):
            return {"code": "UNTRACKED_CONFLICT",
                    "message": f"未跟踪文件 {untracked} 与远端新增目录路径冲突"}, None

    # 重叠分类：未暂存修改 ∩ HEAD→目标变更集
    for item in cls["unstaged_mods"]:
        path, state = item["path"], item["state"]
        if path not in changed_set:
            cls["preserved_mods"].append(path)  # 与远端更新无关，ff 不会触碰
            continue
        if state == "T":
            return {"code": "UNSAFE_TYPECHANGE",
                    "message": f"路径发生类型变化（文件/符号链接互换），无法安全处理: {path}"}, None
        rc, _, _ = run_git(["cat-file", "-e", f"{target_ref}:{path}"], repo, timeout)
        target_has = rc == 0
        if state == "D":  # 工作区已删除
            if target_has:  # 远端修改了本地已删除的文件 → 删除/修改冲突
                return {"code": "DELETE_MODIFY_CONFLICT",
                        "message": f"本地已删除 {path}，但远端修改了它；请人工确认"}, None
            cls["safe_deletes"].append(path)  # 远端也删除 → 无需处理
            continue
        if not target_has:  # 工作区修改了远端已删除的文件 → 修改/删除冲突
            return {"code": "MODIFY_DELETE_CONFLICT",
                    "message": f"本地修改了 {path}，但远端已删除它；请人工确认"}, None
        if os.path.islink(os.path.join(repo, path)):
            return {"code": "UNSAFE_SYMLINK",
                    "message": f"修改路径是符号链接，无法安全处理: {path}"}, None
        rc, _, _ = run_git(["diff", "--quiet", target_ref, "--", path], repo, timeout)
        if rc == 0:  # 工作区内容 == 远端目标 Blob → 伪修改
            cls["pseudo_mods"].append(path)
        else:        # 真实本地修改 → 备份 + 还原
            cls["real_mods"].append(path)
    cls["backups_needed"] = list(cls["real_mods"]) + list(cls["pseudo_mods"])
    return None, cls


# ---------------------------------------------------------------------------
# 单仓库同步
# ---------------------------------------------------------------------------

def sync_one(repo: str, remote: str, branch: str, preserve_local: bool,
             runtime_ws: str | None, dry_run: bool, timeout: int,
             all_repo_roots: list) -> dict:
    """同步单个仓库，返回结果 dict（永不抛异常，失败转结果）。"""
    r: dict = {
        "repo": repo, "branch": branch, "remote": remote,
        "before_head": None, "remote_head": None, "after_head": None,
        "ahead": None, "behind": None, "committed_tree_equal": None,
        "worktree_status": [], "changed_files": [], "backup_files": [],
        "action": "none", "success": False, "error": None,
        "staged_files": [], "untracked_files": [], "preserved_files": [],
        "pseudo_mod_files": [], "restored_files": [], "expected_modified_files": [],
        "local_mods_as_expected": None, "backup_dir": None, "dry_run": dry_run,
    }

    def stop(code: str, message: str, hint: str = "") -> dict:
        r["error"] = {"code": code, "message": message}
        if hint:
            r["error"]["hint"] = hint
        return r

    # 1. 是否 Git 仓库
    rc, out, err = run_git(["rev-parse", "--show-toplevel"], repo, timeout)
    if rc != 0:
        return stop("NOT_A_GIT_REPO", f"路径不是 Git 仓库: {repo}", err.strip() or out.strip())
    repo_root = Path(out.strip()).resolve()
    repo = str(repo_root)

    # 2. 中间状态守卫（merge/rebase 进行中）
    rc, git_dir, _ = run_git(["rev-parse", "--absolute-git-dir"], repo, timeout)
    if rc == 0:
        gd = Path(git_dir.strip())
        for marker, code, msg in (
            ("MERGE_HEAD", "MID_MERGE_STATE", "仓库处于未完成的 merge 状态"),
            ("rebase-merge", "MID_REBASE_STATE", "仓库处于未完成的 rebase 状态"),
            ("rebase-apply", "MID_REBASE_STATE", "仓库处于未完成的 rebase/am 状态"),
        ):
            if (gd / marker).exists():
                return stop(code, f"{msg}（{gd / marker} 存在），请先人工处理")

    # 3. remote 是否存在
    rc, _, err = run_git(["remote", "get-url", remote], repo, timeout)
    if rc != 0:
        return stop("REMOTE_NOT_FOUND", f"仓库不存在 remote: {remote}", err.strip())

    # 4. 当前分支是否等于 --branch（不自动切换）
    rc, out, _ = run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo, timeout)
    current = out.strip()
    if rc != 0 or current == "HEAD" or current != branch:
        return stop("BRANCH_MISMATCH",
                    f"当前分支为 {current or '（detached HEAD）'}，与目标分支 {branch} 不一致；"
                    "不自动切换分支，请人工确认后重试")

    # 5. 记录本地 HEAD
    rc, before_head, _ = run_git(["rev-parse", "HEAD"], repo, timeout)
    if rc != 0:
        return stop("HEAD_UNRESOLVED", "无法解析本地 HEAD", before_head)
    before_head = before_head.strip()
    r["before_head"] = before_head

    # 6. ls-remote 查询远端服务器真实分支（不依赖本地过期的 origin/<branch>）
    rc, out, err = run_git(["ls-remote", remote, f"refs/heads/{branch}"], repo, timeout)
    if rc != 0:
        return stop("LS_REMOTE_FAILED", f"ls-remote 查询 {remote} 失败", err.strip() or out.strip())
    remote_lines = [l for l in out.splitlines() if l.strip()]
    if not remote_lines:
        return stop("REMOTE_BRANCH_NOT_FOUND",
                    f"远端 {remote} 上不存在同名分支 refs/heads/{branch}")
    remote_head = remote_lines[0].split("\t")[0].strip()
    r["remote_head"] = remote_head

    # 7. 精确 refspec fetch：只更新目标分支的远端跟踪引用，不碰其他分支
    tracking_ref = f"refs/remotes/{remote}/{branch}"
    rc, out, err = run_git(["fetch", remote, f"refs/heads/{branch}:{tracking_ref}"], repo, timeout)
    if rc != 0:
        return stop("FETCH_FAILED", f"fetch {remote} refs/heads/{branch} 失败", err.strip() or out.strip())
    rc, fetched, _ = run_git(["rev-parse", "--verify", "--quiet", tracking_ref], repo, timeout)
    if rc != 0 or fetched.strip() != remote_head:
        return stop("UNCLEAR_REFS",
                    f"fetch 后 {tracking_ref} 与远端 {remote_head[:12]} 不一致，"
                    "引用关系无法判断（远端历史可能被改写），停止同步")

    # 8. ahead/behind（相对目标提交）
    rc, out, _ = run_git(["rev-list", "--left-right", "--count", f"HEAD...{remote_head}"], repo, timeout)
    if rc != 0:
        return stop("AHEAD_BEHIND_FAILED", "rev-list 计算 ahead/behind 失败", out)
    ahead_s, behind_s = out.split()
    ahead, behind = int(ahead_s), int(behind_s)
    r["ahead"], r["behind"] = ahead, behind

    if ahead > 0 and behind > 0:
        return stop("DIVERGED",
                    f"本地分支与远端分叉（ahead {ahead} / behind {behind}）；"
                    "不自动 merge/rebase，请人工确认处理方式")
    if ahead > 0:
        return stop("LOCAL_AHEAD",
                    f"本地分支领先远端 {ahead} 个提交（无落后）；"
                    "不覆盖本地提交，确认是否需要 push")

    # 9. 工作区状态分类（porcelain 前导空格已保留）
    rc, status_out, _ = run_git(["status", "--porcelain"], repo, timeout)
    if rc != 0:
        return stop("STATUS_FAILED", "git status 失败", status_out)
    entries = parse_porcelain(status_out)
    rc, unmerged_out, _ = run_git(["ls-files", "--unmerged"], repo, timeout)
    if rc == 0 and unmerged_out.strip():
        return stop("UNMERGED_INDEX", "index 存在未合并条目，请先解决冲突")

    staged = [f"{e['xy']} {e['path']}" for e in entries
              if e["xy"] != "??" and e["x"] not in (" ", "?")]
    untracked = [e["path"] for e in entries if e["xy"] == "??"]
    r["staged_files"], r["untracked_files"] = staged, untracked
    if staged:
        return stop("STAGED_CHANGES",
                    "暂存区存在修改，默认停止（已暂存内容不属于自动同步范围）；"
                    "请先提交或人工处理", "; ".join(staged[:5]))

    # 10. 已是最新：无需变更，工作区状态原样保留
    if behind == 0:
        r["action"] = "up-to-date"
        r["after_head"] = before_head
        r["committed_tree_equal"] = True
        r["worktree_status"] = [e["raw"] for e in entries]
        r["success"] = True
        r["local_mods_as_expected"] = True
        return r

    # 11. 需要更新：计算 HEAD→目标变更集
    rc, out, _ = run_git(["diff", "--name-only", "HEAD", remote_head], repo, timeout)
    if rc != 0:
        return stop("DIFF_FAILED", "计算 HEAD→远端目标差异失败", out)
    changed_paths = [unquote_git_path(l.strip()) for l in out.splitlines() if l.strip()]
    r["changed_files"] = changed_paths
    rc, out, _ = run_git(["diff", "--name-only", "--diff-filter=A", "HEAD", remote_head], repo, timeout)
    added_paths = {unquote_git_path(l.strip()) for l in out.splitlines() if l.strip()} if rc == 0 else set()

    cls: dict = {"staged": staged, "unstaged_mods": [], "untracked": untracked,
                 "pseudo_mods": [], "real_mods": [], "safe_deletes": [],
                 "preserved_mods": [], "backups_needed": []}
    if entries:
        if not preserve_local:
            dirty_desc = "; ".join(e["raw"] for e in entries[:5])
            return stop("DIRTY_WORKTREE",
                        "工作区不干净且未指定 --preserve-local，不自动处理本地修改；"
                        "确认后加 --preserve-local 或先人工清理", dirty_desc)
        err_obj, cls = classify_local_changes(repo, entries, changed_paths, added_paths,
                                              remote_head, timeout)
        if err_obj:
            return stop(err_obj["code"], err_obj["message"])
        r["preserved_files"] = cls["preserved_mods"]
        r["pseudo_mod_files"] = cls["pseudo_mods"]

    backups_needed = cls["backups_needed"]

    # 12. dry-run：到此为止，输出计划（不修改任何文件）
    if dry_run:
        r["action"] = "fast-forward(planned)"
        r["success"] = True
        r["expected_modified_files"] = sorted(set(cls["real_mods"]) | set(cls["preserved_mods"]))
        r["backup_files"] = [{"original_path": p, "kind": "planned"} for p in backups_needed]
        return r

    # 13. 备份（真实修改与伪修改都备份，失败时可恢复现场）
    manifest_path: Path | None = None
    manifest_payload: dict = {}
    if backups_needed:
        if not runtime_ws:
            return stop("RUNTIME_WORKSPACE_REQUIRED",
                        "需要备份本地修改但未提供 --runtime-workspace")
        ws_err = validate_backup_location(runtime_ws, all_repo_roots)
        if ws_err:
            return stop("RUNTIME_WORKSPACE_INVALID", ws_err)
        backup_dir = compute_backup_dir(runtime_ws, repo_root)
        r["backup_dir"] = str(backup_dir)
        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return stop("BACKUP_FAILED", f"创建备份目录失败: {exc}")
        stamp = datetime.datetime.now().strftime("%H%M%S%f")
        manifest_payload = {
            "repo": repo, "branch": branch, "remote": remote,
            "before_head": before_head, "remote_head": remote_head,
            "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "entries": [],
        }
        try:
            for path in backups_needed:
                kind = "pseudo-mod" if path in cls["pseudo_mods"] else "real-mod"
                record = backup_worktree_file(repo_root, backup_dir, path, kind, stamp)
                manifest_payload["entries"].append(record)
                r["backup_files"].append(record)
            manifest_path = unique_path(backup_dir, "backup-manifest", ".json")
            manifest_path.write_text(json.dumps(manifest_payload, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
        except (OSError, IOError) as exc:
            # 备份阶段失败：还原本次已完成的备份，保持现场
            for record in r["backup_files"]:
                if not record.get("restored"):
                    try:
                        restore_backup(repo_root, record)
                    except OSError:
                        pass
            return stop("BACKUP_FAILED", f"备份失败（已尽量还原已备份文件）: {exc}")

    def flush_manifest() -> None:
        """manifest 是本次运行新建的文件，允许原地回填更新。"""
        if manifest_path is None:
            return
        try:
            manifest_payload["entries"] = r["backup_files"]
            manifest_payload["after_head"] = r["after_head"]
            manifest_path.write_text(json.dumps(manifest_payload, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
        except OSError:
            pass

    # 14. 把重叠修改恢复到当前 HEAD，让 ff-only 通过脏检查
    overlap_to_checkout = cls["real_mods"] + cls["pseudo_mods"]
    if overlap_to_checkout:
        rc, out, err = run_git(["checkout", "HEAD", "--", *overlap_to_checkout], repo, timeout)
        if rc != 0:
            for record in r["backup_files"]:
                try:
                    restore_backup(repo_root, record)
                except OSError:
                    pass
            flush_manifest()
            return stop("CHECKOUT_FAILED",
                        "恢复重叠文件到 HEAD 失败（已还原备份）", err.strip() or out.strip())

    # 15. fast-forward 更新（唯一允许的更新方式）
    rc, out, err = run_git(["merge", "--ff-only", remote_head], repo, timeout)
    if rc != 0:
        for record in r["backup_files"]:
            try:
                restore_backup(repo_root, record)
            except OSError:
                pass
        flush_manifest()
        return stop("MERGE_FAILED",
                    "git merge --ff-only 失败（已尽量还原备份文件，现场保留）",
                    err.strip() or out.strip())

    # 16. 字节级还原本地修改
    restore_errors = []
    for record in r["backup_files"]:
        try:
            restore_backup(repo_root, record)
            r["restored_files"].append(record["original_path"])
        except OSError as exc:
            restore_errors.append(f"{record['original_path']}: {exc}")
    if restore_errors:
        flush_manifest()
        return stop("RESTORE_FAILED", "部分备份文件还原失败，现场保留；请人工核对",
                    "; ".join(restore_errors))

    # 17. 同步后验证
    rc, out, _ = run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo, timeout)
    if rc != 0 or out.strip() != branch:
        return stop("VERIFY_FAILED", f"同步后当前分支异常: {out.strip() or 'unknown'}")
    rc, after_head, _ = run_git(["rev-parse", "HEAD"], repo, timeout)
    after_head = after_head.strip()
    r["after_head"] = after_head
    if after_head != remote_head:
        return stop("VERIFY_FAILED",
                    f"同步后 HEAD（{after_head[:12]}）与远端（{remote_head[:12]}）不一致")
    rc, out, _ = run_git(["rev-list", "--left-right", "--count", f"HEAD...{remote_head}"], repo, timeout)
    if rc != 0:
        return stop("VERIFY_FAILED", "同步后 ahead/behind 计算失败")
    a2, b2 = (int(x) for x in out.split())
    r["ahead"], r["behind"] = a2, b2
    if a2 != 0 or b2 != 0:
        return stop("VERIFY_FAILED", f"同步后 ahead/behind 不为 0/0（{a2}/{b2}）")
    rc, out, _ = run_git(["rev-parse", f"{after_head}^{{tree}}"], repo, timeout)
    rc2, out2, _ = run_git(["rev-parse", f"{remote_head}^{{tree}}"], repo, timeout)
    tree_equal = rc == 0 and rc2 == 0 and out.strip() == out2.strip()
    r["committed_tree_equal"] = tree_equal
    if not tree_equal:
        return stop("VERIFY_FAILED", "同步后提交树与远端不一致")

    rc, status_out, _ = run_git(["status", "--porcelain"], repo, timeout)
    final_entries = parse_porcelain(status_out) if rc == 0 else []
    r["worktree_status"] = [e["raw"] for e in final_entries]
    expected_modified = set(cls["real_mods"]) | set(cls["preserved_mods"])
    actual_modified = {e["path"] for e in final_entries
                       if e["xy"] != "??" and e["y"] in WORKTREE_DIRTY_CHARS}
    actual_untracked = {e["path"] for e in final_entries if e["xy"] == "??"}
    r["expected_modified_files"] = sorted(expected_modified)
    r["local_mods_as_expected"] = (
        actual_modified == expected_modified and actual_untracked == set(untracked)
    )
    if not r["local_mods_as_expected"]:
        flush_manifest()
        return stop("VERIFY_FAILED",
                    "同步后本地修改列表与预期不一致，请人工核对；"
                    f"预期 modified={sorted(expected_modified)}，"
                    f"实际 modified={sorted(actual_modified)}，"
                    f"预期 untracked={sorted(untracked)}，实际 untracked={sorted(actual_untracked)}")

    flush_manifest()
    r["action"] = "fast-forward"
    r["success"] = True
    return r


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main(argv: list | None = None) -> int:
    # 注意：sync_one 内部已尽量自捕获；此处再兜底，确保单个仓库的意外异常不会掩盖其他仓库结果
    parser = argparse.ArgumentParser(
        prog=SCRIPT_NAME, description="批量安全同步多仓库当前分支到远端同名分支（仅 fast-forward）")
    parser.add_argument("--repo", action="append", required=True, metavar="路径",
                        help="目标仓库路径，可重复传多个")
    parser.add_argument("--branch", required=True, metavar="分支名",
                        help="要同步的分支名（当前分支必须等于它，不自动切换）")
    parser.add_argument("--remote", default="origin", metavar="名称", help="远端名称（默认 origin）")
    parser.add_argument("--preserve-local", action="store_true",
                        help="保留本地未暂存修改：伪修改自动变干净，真实修改备份后还原")
    parser.add_argument("--runtime-workspace", default=None, metavar="工作空间",
                        help="备份根目录所在工作空间（备份写入 <ws>/.agents/out/YYYYMMDD/git-flow/<repo>/）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只检查与输出计划，不修改任何文件（可用于远端一致性检查）")
    parser.add_argument("--timeout", type=int, default=300, metavar="秒",
                        help="单条 git 命令超时（默认 300 秒）")
    args = parser.parse_args(argv)

    for repo in args.repo:
        if not os.path.isdir(repo):
            print(json.dumps({
                "status": "usage-error",
                "error": {"error_code": "INVALID_ARGUMENT",
                          "message": f"--repo 路径不存在或不是目录: {repo}"},
            }, ensure_ascii=False))
            return 2

    all_repo_roots = []
    for repo in args.repo:
        rc, out, _ = run_git(["rev-parse", "--show-toplevel"], repo, args.timeout)
        all_repo_roots.append(Path(out.strip()).resolve() if rc == 0 else Path(repo).resolve())

    results = []
    for i, repo in enumerate(args.repo, 1):
        log(f"[{i}/{len(args.repo)}] 开始同步: {repo} (branch={args.branch}, remote={args.remote}, "
            f"preserve-local={args.preserve_local}, dry-run={args.dry_run})")
        try:
            result = sync_one(repo, args.remote, args.branch, args.preserve_local,
                              args.runtime_workspace, args.dry_run, args.timeout, all_repo_roots)
        except Exception as exc:  # noqa: BLE001 — 意外异常转为该仓库的失败结果，不影响其他仓库
            result = {
                "repo": repo, "branch": args.branch, "remote": args.remote,
                "before_head": None, "remote_head": None, "after_head": None,
                "ahead": None, "behind": None, "committed_tree_equal": None,
                "worktree_status": [], "changed_files": [], "backup_files": [],
                "action": "none", "success": False,
                "error": {"code": "INTERNAL_ERROR", "message": f"未预期的异常: {exc}"},
                "dry_run": args.dry_run,
            }
        results.append(result)
        state = "成功" if result["success"] else f"停止（{result['error']['code']}）"
        log(f"[{i}/{len(args.repo)}] {repo}: {result['action']} → {state}")

    succeeded = sum(1 for x in results if x["success"])
    failed = len(results) - succeeded
    print(json.dumps({
        "status": "ok" if failed == 0 else "partial",
        "data": {
            "results": results,
            "summary": {"total": len(results), "succeeded": succeeded, "failed": failed,
                        "dry_run": args.dry_run},
        },
        "error": None,
    }, ensure_ascii=False))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
