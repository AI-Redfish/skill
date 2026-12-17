#!/usr/bin/env python3
"""test_sync_repositories.py — sync_repositories.py 单元/集成测试（unittest，纯标准库）。

通过在临时目录搭建 bare 远程 + clone 工作仓库的 fixture，端到端验证：
正常（fast-forward / up-to-date / 伪修改自动变干净）、
边界（真实修改备份还原、无关修改保留、删除/删除）、
错误（staged / untracked 冲突 / 分支不匹配 / 本地领先 / 分叉 / 远端无分支），
以及 porcelain 前导空格解析与多仓库部分失败场景。

用法: python3 -m unittest discover -s tests -v   （在 skill 目录下执行）
依赖: git ≥2.20；Python 3.9+。
注意: 测试全部使用临时 fixture，不触碰任何真实业务仓库。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "sync_repositories.py"
BRANCH = "feature/sync-demo"


def sh(args: list, cwd: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def git(cwd, *args) -> subprocess.CompletedProcess:
    return sh(["git", *args], cwd=str(cwd))


def write_file(path: Path, content: str) -> None:
    """统一 LF 换行写入，避免 Windows 文本模式换行转换干扰字节断言。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)


def sha256_of(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def today_str() -> str:
    return datetime.date.today().strftime("%Y%m%d")


class SyncFixture(unittest.TestCase):
    """搭建 bare 远程 + 工作仓库（分支 BRANCH，初始提交 f.txt=v1）。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.origin = root / "origin.git"
        self.repo = root / "repo"
        self.runtime = root / "runtime"
        self.runtime.mkdir()
        git(root, "init", "--bare", "-b", BRANCH, str(self.origin))
        git(root, "clone", str(self.origin), str(self.repo))
        git(self.repo, "config", "user.email", "t@t")
        git(self.repo, "config", "user.name", "t")
        git(self.repo, "config", "core.autocrlf", "false")
        write_file(self.repo / "f.txt", "v1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-m", "init")
        git(self.repo, "push", "origin", f"HEAD:{BRANCH}")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    # ---- fixture 操作 ----

    def advance_remote(self, changes: dict | None = None, deletes: tuple = (),
                       message: str = "remote update") -> None:
        """用独立 driver clone 在远端制造新提交。

        工作仓库（self.repo）完全不被触碰，因此本地故意保留的
        untracked 文件与未暂存修改不受影响（那正是被测场景的一部分）。
        """
        driver = Path(self.tmp.name) / "driver"
        if not driver.exists():
            git(self.tmp.name, "clone", str(self.origin), str(driver))
            git(driver, "config", "user.email", "t@t")
            git(driver, "config", "user.name", "t")
            git(driver, "config", "core.autocrlf", "false")
        paths = []
        for rel, content in (changes or {}).items():
            write_file(driver / rel, content)
            paths.append(rel)
        for rel in deletes:
            os.remove(driver / rel)
            paths.append(rel)
        if paths:
            git(driver, "add", "--", *paths)
        git(driver, "commit", "-m", message)
        git(driver, "push", "origin", f"HEAD:{BRANCH}")

    def local_commit(self, rel: str, content: str, message: str = "local work") -> str:
        """在本地仓库制造一个不推送的提交，返回其完整 hash。"""
        write_file(self.repo / rel, content)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-m", message)
        return git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def remote_head(self) -> str:
        out = git(self.repo, "ls-remote", "origin", f"refs/heads/{BRANCH}").stdout
        return out.split("\t")[0].strip()

    def backup_dir(self, repo_name: str = "repo") -> Path:
        return self.runtime / ".agents" / "out" / today_str() / "git-flow" / repo_name

    # ---- 脚本执行 ----

    def run_sync(self, *repos, extra: tuple = (), branch: str = BRANCH) -> tuple:
        cmd = [sys.executable, str(SCRIPT), "--branch", branch]
        for r in repos:
            cmd += ["--repo", str(r)]
        cmd += ["--runtime-workspace", str(self.runtime), *extra]
        proc = sh(cmd)
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            data = None
            print("STDOUT:", proc.stdout[:2000], file=sys.stderr)
            print("STDERR:", proc.stderr[:2000], file=sys.stderr)
        return proc.returncode, data

    def assert_result(self, data: dict, repo_path, success: bool, code: str | None = None) -> dict:
        self.assertIsNotNone(data, "脚本 stdout 不是合法 JSON")
        results = data["data"]["results"]
        self.assertEqual(len(results), 1)
        r = results[0]
        self.assertEqual(Path(r["repo"]).resolve(), Path(repo_path).resolve())
        self.assertEqual(r["success"], success, f"error={r['error']}")
        if code is not None:
            self.assertEqual(r["error"]["code"], code)
        else:
            self.assertIsNone(r["error"])
        return r

    def head_of(self) -> str:
        return git(self.repo, "rev-parse", "HEAD").stdout.strip()


class TestHappyPath(SyncFixture):
    """场景 1/2：干净仓库 fast-forward 与 up-to-date。"""

    def test_01_clean_fast_forward(self):
        self.advance_remote({"f2.txt": "new\n"})
        remote = self.remote_head()
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 0)
        r = self.assert_result(data, self.repo, True)
        self.assertEqual(r["action"], "fast-forward")
        self.assertEqual(r["after_head"], remote)
        self.assertEqual(r["remote_head"], remote)
        self.assertEqual((r["ahead"], r["behind"]), (0, 0))
        self.assertTrue(r["committed_tree_equal"])
        self.assertEqual(r["changed_files"], ["f2.txt"])
        self.assertTrue((self.repo / "f2.txt").exists())
        self.assertEqual(r["worktree_status"], [])
        self.assertEqual(r["backup_files"], [])

    def test_02_up_to_date(self):
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 0)
        r = self.assert_result(data, self.repo, True)
        self.assertEqual(r["action"], "up-to-date")
        self.assertEqual(r["before_head"], r["after_head"])
        self.assertEqual(r["changed_files"], [])

    def test_18_dirty_up_to_date_no_mutation(self):
        """补充：已是最新且工作区有修改 → 成功返回 up-to-date，修改原样保留。"""
        write_file(self.repo / "f.txt", "local-edit\n")
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 0)
        r = self.assert_result(data, self.repo, True)
        self.assertEqual(r["action"], "up-to-date")
        self.assertEqual((self.repo / "f.txt").read_text(encoding="utf-8"), "local-edit\n")


class TestLocalModifications(SyncFixture):
    """场景 3/4/5/15：无关修改保留、伪修改变干净、真实修改备份还原、备份名唯一。"""

    def test_03_unrelated_mod_preserved(self):
        self.advance_remote({"f2.txt": "new\n"})
        write_file(self.repo / "f.txt", "local-edit\n")
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 0)
        r = self.assert_result(data, self.repo, True)
        self.assertEqual(r["action"], "fast-forward")
        self.assertEqual((self.repo / "f.txt").read_text(encoding="utf-8"), "local-edit\n")
        self.assertIn("f.txt", r["preserved_files"])
        self.assertEqual(r["backup_files"], [])  # 与远端更新无关，不备份不触碰
        self.assertTrue(any("f.txt" in line for line in r["worktree_status"]))

    def test_04_pseudo_mod_becomes_clean(self):
        """工作区内容已等于远端目标版本 → 更新成功且不误报冲突，更新后变干净。"""
        self.advance_remote({"f.txt": "v2\n"})
        write_file(self.repo / "f.txt", "v2\n")  # 与远端目标内容相同
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 0)
        r = self.assert_result(data, self.repo, True)
        self.assertEqual(r["action"], "fast-forward")
        self.assertEqual(r["pseudo_mod_files"], ["f.txt"])
        self.assertEqual(r["worktree_status"], [])  # 更新后变干净
        self.assertEqual((self.repo / "f.txt").read_text(encoding="utf-8"), "v2\n")

    def test_05_real_mod_backup_restore_sha256(self):
        """本地修改与远端同路径内容不同 → 备份、更新、还原成功，SHA-256 一致。"""
        self.advance_remote({"f.txt": "remote-edit\n"})
        write_file(self.repo / "f.txt", "local-edit\n")
        original_sha = sha256_of(self.repo / "f.txt")
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 0)
        r = self.assert_result(data, self.repo, True)
        self.assertEqual(r["action"], "fast-forward")
        self.assertEqual(r["restored_files"], ["f.txt"])
        self.assertEqual((self.repo / "f.txt").read_text(encoding="utf-8"), "local-edit\n")
        record = r["backup_files"][0]
        self.assertEqual(record["original_path"], "f.txt")
        self.assertEqual(record["kind"], "real-mod")
        self.assertTrue(record["restored"])
        self.assertTrue(record["sha256_match"])
        self.assertEqual(record["sha256"], original_sha)
        self.assertEqual(record["restored_sha256"], original_sha)
        self.assertEqual(record["size_bytes"], len(b"local-edit\n"))
        # 备份文件与 manifest 落在运行时工作空间 out 目录
        bdir = self.backup_dir()
        self.assertTrue((bdir / Path(record["backup_path"]).name).exists())
        manifests = list(bdir.glob("backup-manifest*.json"))
        self.assertEqual(len(manifests), 1)
        manifest = json.loads(manifests[0].read_text(encoding="utf-8"))
        self.assertEqual(manifest["entries"][0]["sha256"], original_sha)
        self.assertTrue(manifest["entries"][0]["sha256_match"])

    def test_15_backup_names_unique_same_basename(self):
        """不同目录同名文件同时修改 → 备份文件名互不冲突，还原内容正确。"""
        # 先让两文件成为被 git 跟踪的文件（否则本地会判为 untracked 冲突）
        self.advance_remote({"a/lock.txt": "base-a\n", "b/lock.txt": "base-b\n"},
                            message="add lock files")
        git(self.repo, "fetch", "origin", f"refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
        git(self.repo, "merge", "--ff-only", f"origin/{BRANCH}")  # fixture 内操作，非被测代码
        # 本地修改 + 远端同路径推进 → 真实重叠修改
        write_file(self.repo / "a" / "lock.txt", "LA\n")
        write_file(self.repo / "b" / "lock.txt", "LB\n")
        self.advance_remote({"a/lock.txt": "RA\n", "b/lock.txt": "RB\n"},
                            message="remote edit lock files")
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 0)
        r = self.assert_result(data, self.repo, True)
        names = {Path(rec["backup_path"]).name for rec in r["backup_files"]}
        self.assertEqual(len(names), 2)
        self.assertEqual((self.repo / "a" / "lock.txt").read_text(encoding="utf-8"), "LA\n")
        self.assertEqual((self.repo / "b" / "lock.txt").read_text(encoding="utf-8"), "LB\n")

    def test_14_backup_no_overwrite(self):
        """同一天两次需要备份 → 新备份追加，旧备份与旧 manifest 原样保留。"""
        self.advance_remote({"f.txt": "remote-edit-1\n"})
        write_file(self.repo / "f.txt", "local-edit\n")
        rc, _ = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 0)
        bdir = self.backup_dir()
        first_backups = sorted(p.name for p in bdir.glob("*.bak"))
        first_manifests = sorted(p.name for p in bdir.glob("backup-manifest*.json"))
        self.assertEqual(len(first_backups), 1)
        # 第二轮：远端再前进一格，本地修改保持，再次触发备份
        self.advance_remote({"f.txt": "remote-edit-2\n"})
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 0)
        r = self.assert_result(data, self.repo, True)
        second_backups = sorted(p.name for p in bdir.glob("*.bak"))
        self.assertEqual(len(second_backups), 2)
        self.assertTrue(set(first_backups) <= set(second_backups))  # 旧备份未被覆盖
        self.assertEqual(len(list(bdir.glob("backup-manifest*.json"))), 2)
        self.assertEqual((self.repo / "f.txt").read_text(encoding="utf-8"), "local-edit\n")
        self.assertEqual(len(r["backup_files"]), 1)
        self.assertNotEqual(r["backup_files"][0]["backup_path"],
                            str(bdir / first_backups[0]))

    def test_19_delete_delete_passthrough(self):
        """补充：本地删除且远端也删除 → 正常同步，删除保留，无需备份。"""
        self.advance_remote(deletes=("f.txt",))
        os.remove(self.repo / "f.txt")
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 0)
        r = self.assert_result(data, self.repo, True)
        self.assertEqual(r["action"], "fast-forward")
        self.assertFalse((self.repo / "f.txt").exists())
        self.assertEqual(r["backup_files"], [])
        self.assertEqual(r["worktree_status"], [])

    def test_20_delete_vs_remote_modify_stop(self):
        """补充：本地删除但远端修改同路径 → 停止并报告，现场不改动。"""
        self.advance_remote({"f.txt": "remote-edit\n"})
        os.remove(self.repo / "f.txt")
        before = self.head_of()
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 1)
        r = self.assert_result(data, self.repo, False, "DELETE_MODIFY_CONFLICT")
        self.assertEqual(self.head_of(), before)
        self.assertFalse((self.repo / "f.txt").exists())


class TestStopConditions(SyncFixture):
    """场景 6/7/8/9/10/11：各停止条件与现场保护。"""

    def test_06_staged_changes_stop(self):
        self.advance_remote({"f2.txt": "new\n"})
        write_file(self.repo / "g.txt", "staged\n")
        git(self.repo, "add", "g.txt")
        before = self.head_of()
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 1)
        r = self.assert_result(data, self.repo, False, "STAGED_CHANGES")
        self.assertEqual(self.head_of(), before)  # 未发生任何更新
        self.assertFalse((self.repo / "f2.txt").exists())
        self.assertTrue(git(self.repo, "diff", "--cached", "--quiet").returncode == 1)

    def test_07_untracked_conflict_stop(self):
        write_file(self.repo / "h.txt", "local\n")
        self.advance_remote({"h.txt": "remote\n"})
        before = self.head_of()
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 1)
        r = self.assert_result(data, self.repo, False, "UNTRACKED_CONFLICT")
        self.assertEqual(self.head_of(), before)
        self.assertEqual((self.repo / "h.txt").read_text(encoding="utf-8"), "local\n")

    def test_08_branch_mismatch_stop(self):
        self.advance_remote({"f2.txt": "new\n"})
        git(self.repo, "checkout", "-b", "other-branch")
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 1)
        r = self.assert_result(data, self.repo, False, "BRANCH_MISMATCH")
        self.assertEqual(git(self.repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(),
                         "other-branch")  # 未自动切换分支
        self.assertFalse((self.repo / "f2.txt").exists())

    def test_09_local_ahead_stop(self):
        local_hash = self.local_commit("f3.txt", "local only\n")
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 1)
        r = self.assert_result(data, self.repo, False, "LOCAL_AHEAD")
        self.assertEqual(self.head_of(), local_hash)  # 本地提交未被覆盖
        self.assertTrue((self.repo / "f3.txt").exists())

    def test_10_diverged_stop(self):
        """本地与远端各有新提交 → 停止，不自动 merge/rebase。"""
        self.advance_remote({"remote-only.txt": "remote\n"})  # driver 推进远端
        local_hash = self.local_commit("local-only.txt", "local\n")
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",))
        self.assertEqual(rc, 1)
        r = self.assert_result(data, self.repo, False, "DIVERGED")
        self.assertEqual(self.head_of(), local_hash)
        self.assertFalse((self.repo / "remote-only.txt").exists())  # 远端提交未合入
        self.assertTrue((self.repo / "local-only.txt").exists())    # 本地提交保留

    def test_11_remote_branch_missing(self):
        """当前分支本地存在但远端没有同名分支 → 报告清晰错误。"""
        git(self.repo, "checkout", "-b", "local-only-branch")
        rc, data = self.run_sync(self.repo, extra=("--preserve-local",),
                                 branch="local-only-branch")
        self.assertEqual(rc, 1)
        r = self.assert_result(data, self.repo, False, "REMOTE_BRANCH_NOT_FOUND")
        self.assertIn("local-only-branch", r["error"]["message"])

    def test_17_dirty_without_preserve_local_stop(self):
        """工作区有修改且未加 --preserve-local → 停止并提示。"""
        write_file(self.repo / "f.txt", "local-edit\n")
        self.advance_remote({"f2.txt": "new\n"})
        before = self.head_of()
        rc, data = self.run_sync(self.repo)
        self.assertEqual(rc, 1)
        r = self.assert_result(data, self.repo, False, "DIRTY_WORKTREE")
        self.assertEqual(self.head_of(), before)

    def test_13b_not_a_git_repo(self):
        rc, data = self.run_sync(self.tmp.name)
        self.assertEqual(rc, 1)
        self.assert_result(data, self.tmp.name, False, "NOT_A_GIT_REPO")


class TestMultiRepo(SyncFixture):
    """场景 13：多仓库一个成功一个失败，两个结果都返回。"""

    def test_13_multi_repo_partial(self):
        # 仓库 A：干净落后，可成功 ff
        repo_a = Path(self.tmp.name) / "repo-a"
        git(self.tmp.name, "clone", str(self.origin), str(repo_a))
        git(repo_a, "config", "user.email", "t@t")
        git(repo_a, "config", "user.name", "t")
        git(repo_a, "config", "core.autocrlf", "false")
        # 仓库 B：暂存区有修改，将停止
        repo_b = Path(self.tmp.name) / "repo-b"
        git(self.tmp.name, "clone", str(self.origin), str(repo_b))
        git(repo_b, "config", "user.email", "t@t")
        git(repo_b, "config", "user.name", "t")
        git(repo_b, "config", "core.autocrlf", "false")
        write_file(repo_b / "g.txt", "staged\n")
        git(repo_b, "add", "g.txt")
        # 用 driver 制造远端新提交（不影响 A/B 两仓库现场）
        self.advance_remote({"f2.txt": "new\n"})
        remote = self.remote_head()
        rc, data = self.run_sync(repo_a, repo_b, extra=("--preserve-local",))
        self.assertEqual(rc, 1)
        self.assertIsNotNone(data)
        self.assertEqual(data["status"], "partial")
        summary = data["data"]["summary"]
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["succeeded"], 1)
        self.assertEqual(summary["failed"], 1)
        results = data["data"]["results"]
        self.assertEqual(len(results), 2)
        by_repo = {Path(r["repo"]).name: r for r in results}
        self.assertEqual(by_repo["repo-a"]["action"], "fast-forward")
        self.assertEqual(by_repo["repo-a"]["after_head"], remote)
        self.assertEqual(by_repo["repo-b"]["error"]["code"], "STAGED_CHANGES")
        self.assertFalse((repo_b / "f2.txt").exists())  # B 未被更新


class TestPorcelainParsing(unittest.TestCase):
    """场景 12：porcelain 前导空格解析（纯函数级）。"""

    @classmethod
    def setUpClass(cls):
        from importlib.util import module_from_spec, spec_from_file_location
        spec = spec_from_file_location("sync_repo", SCRIPT)
        cls.mod = module_from_spec(spec)
        spec.loader.exec_module(cls.mod)

    def test_unstaged_mod_keeps_leading_space(self):
        e = self.mod.parse_porcelain_line(" M f.txt")
        self.assertEqual(e["xy"], " M")
        self.assertEqual(e["x"], " ")
        self.assertEqual(e["y"], "M")
        self.assertEqual(e["path"], "f.txt")
        self.assertEqual(e["raw"], " M f.txt")  # 原始行保留前导空格

    def test_staged_entry(self):
        e = self.mod.parse_porcelain_line("M  g.txt")
        self.assertEqual(e["xy"], "M ")
        self.assertEqual(e["path"], "g.txt")

    def test_untracked_entry(self):
        e = self.mod.parse_porcelain_line("?? h.txt")
        self.assertEqual(e["xy"], "??")
        self.assertEqual(e["path"], "h.txt")

    def test_mixed_state(self):
        e = self.mod.parse_porcelain_line("MM d.txt")
        self.assertEqual(e["x"], "M")
        self.assertEqual(e["y"], "M")

    def test_untracked_dir_entry(self):
        e = self.mod.parse_porcelain_line("?? build/")
        self.assertEqual(e["path"], "build/")

    def test_quoted_path_unquote(self):
        e = self.mod.parse_porcelain_line(' M "\\346\\226\\207\\346\\241\\243.txt"')
        self.assertEqual(e["path"], "文档.txt")

    def test_rename_entry_takes_new_path(self):
        e = self.mod.parse_porcelain_line("R  old.txt -> new.txt")
        self.assertEqual(e["path"], "new.txt")

    def test_full_output_parsing(self):
        entries = self.mod.parse_porcelain(" M a.txt\nM  b.txt\n?? c.txt\n")
        self.assertEqual([e["path"] for e in entries], ["a.txt", "b.txt", "c.txt"])
        self.assertEqual([e["raw"] for e in entries], [" M a.txt", "M  b.txt", "?? c.txt"])

    def test_unrelated_mod_is_preserved_not_conflict(self):
        """集成补充：未暂存修改路径不在变更集 → 归类 preserved（前导空格正确解析的前提）。"""
        # 通过 classify_local_changes 直接验证解析结果不被空格干扰
        entries = [self.mod.parse_porcelain_line(" M f.txt")]
        with tempfile.TemporaryDirectory() as workdir:
            err, cls = self.mod.classify_local_changes(
                workdir, entries, ["other.txt"], set(), "HEAD", 10)
        self.assertIsNone(err)
        self.assertEqual([m["path"] for m in cls["unstaged_mods"]], ["f.txt"])
        self.assertEqual(cls["preserved_mods"], ["f.txt"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
