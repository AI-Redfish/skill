#!/usr/bin/env python3
"""html-pages-publish 回归测试（纯标准库 unittest，完全离线）。

覆盖：
- agentr-pages 流程端到端：mock 网关（tests/mock_agentr.py）上 init → 发布 → 列表 → 删除 → 列表
- git 流程端到端：本地裸仓库充当远端，init → 发布 → 推送 → 远端内容核对 → 列表
- 参数校验：非法 slug、缺 --src、缺 index.html、未初始化配置
- public_url() 对各 provider 的 URL 推导

用法（cwd = html-pages-publish 根目录）：
    python -m unittest discover -s tests -v

退出码：0 = 全部通过；1 = 存在失败。依赖 git 命令行。
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[1]
PUBLISH = SKILL_ROOT / "scripts" / "publish.py"
PY = sys.executable

sys.path.insert(0, str(SKILL_ROOT / "scripts"))
sys.path.insert(0, str(SKILL_ROOT / "tests"))
import mock_agentr  # noqa: E402
import publish as publish_mod  # noqa: E402


def child_env(extra=None) -> dict:
    # Hermetic git: no user/system config (hooks, signing, push defaults), identity via env.
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
           "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "t@example.com",
           "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1"}
    env.pop("GIT_DIR", None)
    if extra:
        env.update(extra)
    return env


def run_publish(*args, cwd=None, check=False):
    proc = subprocess.run([PY, str(PUBLISH), *args], cwd=str(cwd or SKILL_ROOT), env=child_env(),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    if check:
        assert proc.returncode == 0, f"publish.py {args} failed:\n{proc.stdout}\n{proc.stderr}"
    return proc


def make_page(root: Path, name: str = "demo", title: str = "演示页") -> Path:
    page = root / name
    (page / "assets").mkdir(parents=True)
    (page / "index.html").write_text(
        f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{title}</title></head>"
        "<body><h1>hello</h1><img src='assets/logo.svg'></body></html>", encoding="utf-8")
    (page / "assets" / "logo.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    return page


class Sandbox(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="hpp-test-")
        self.root = Path(self._tmp.name)
        self.config = self.root / "config.json"
        self.empty_gitconfig = self.root / "empty.gitconfig"
        self.empty_gitconfig.write_text("", encoding="utf-8")
        os.environ["GIT_CONFIG_GLOBAL"] = str(self.empty_gitconfig)

    def tearDown(self):
        os.environ.pop("GIT_CONFIG_GLOBAL", None)
        self._tmp.cleanup()


class TestAgentrFlow(Sandbox):
    """provider=agentr-pages：全部经 mock 网关的 HTTP 接口完成。"""

    def setUp(self):
        super().setUp()
        self.store = self.root / "store"
        self.store.mkdir()
        mock_agentr.STORE = self.store
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), mock_agentr.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.gateway = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def test_init_publish_list_remove(self):
        page = make_page(self.root)
        common = ["--config", str(self.config)]

        proc = run_publish(*common, "--init", "--provider", "agentr-pages", "--gateway-base", self.gateway,
                           "--site-name", "测试站", check=True)
        cfg = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(cfg["provider"], "agentr-pages")
        self.assertEqual(cfg["gateway_base"], self.gateway)
        self.assertIn("连接正常", proc.stdout)

        proc = run_publish(*common, "--page", "demo", "--src", str(page), check=True)
        self.assertIn("[publish] 已上传 demo", proc.stdout)
        self.assertIn("本次页面(本机): " + self.gateway + "/api/node/pages/demo/", proc.stdout)
        uploaded = self.store / "demo"
        self.assertTrue((uploaded / "index.html").is_file())
        self.assertTrue((uploaded / "assets" / "logo.svg").is_file(), "子目录资源一并上传")
        self.assertTrue((self.store / "nav" / "index.html").is_file(), "导航页同步重建")
        nav = (self.store / "nav" / "index.html").read_text(encoding="utf-8")
        self.assertIn("<h1>测试站</h1>", nav)
        self.assertIn('href="/api/node/pages/demo/index.html">演示页</a>', nav)

        proc = run_publish(*common, "--list", check=True)
        self.assertIn("站点入口: " + self.gateway + "/api/node/pages/nav/", proc.stdout)
        self.assertIn("demo  演示页  ->  " + self.gateway + "/api/node/pages/demo/", proc.stdout)
        self.assertNotIn("  - nav", proc.stdout, "导航页不是用户页面，不应出现在列表里")

        # 第二次操作：接口返回的页面列表此时已包含 nav 自身，导航页不得把自己列成页面
        make_page(self.root, "two", "第二页")
        run_publish(*common, "--page", "two", "--src", str(self.root / "two"), check=True)
        nav = (self.store / "nav" / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="/api/node/pages/demo/index.html">演示页</a>', nav)
        self.assertIn('href="/api/node/pages/two/index.html">第二页</a>', nav)
        self.assertNotIn('href="/api/node/pages/nav/index.html"', nav)
        run_publish(*common, "--remove", "two", check=True)

        proc = run_publish(*common, "--remove", "demo", check=True)
        self.assertIn("[remove] 已删除: demo", proc.stdout)
        self.assertFalse((self.store / "demo").exists())
        proc = run_publish(*common, "--list", check=True)
        self.assertIn("（暂无页面）", proc.stdout)

        proc = run_publish(*common, check=True)
        self.assertIn("[done] 无变更", proc.stdout)

    def test_gateway_down_gives_actionable_error(self):
        # --init 会写好配置再探测网关：网关不通时非零退出，但配置保留
        proc = run_publish("--config", str(self.config), "--init", "--provider", "agentr-pages",
                           "--gateway-base", "http://127.0.0.1:9")
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue(self.config.is_file(), "配置已写入，便于用户改 gateway_base 后重试")
        self.assertIn("无法连接 AgentR 网关", proc.stdout + proc.stderr)
        page = make_page(self.root)
        proc = run_publish("--config", str(self.config), "--page", "demo", "--src", str(page))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("无法连接 AgentR 网关", proc.stdout + proc.stderr)
        self.assertIn("restart.bat", proc.stdout + proc.stderr, "错误信息要带行动项")


class TestGitFlow(Sandbox):
    """git 托管流程：本地裸仓库充当远端（空仓库是 ensure_clone 明确支持的场景）。"""

    def setUp(self):
        super().setUp()
        self.remote = self.root / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", "-b", "master", str(self.remote)], check=True,
                       capture_output=True, env=child_env())
        self.clone_dir = self.root / "clone"

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-C", str(cwd or self.clone_dir), *args], check=True,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", env=child_env())

    def test_init_publish_push_list(self):
        page = make_page(self.root, "demo", "Git 演示页")
        common = ["--config", str(self.config)]

        run_publish(*common, "--init", "--repo-url", str(self.remote), "--provider", "gitcode",
                    "--branch", "master", "--clone-dir", str(self.clone_dir), "--site-name", "Git 站", check=True)
        self.assertTrue((self.clone_dir / ".git").exists(), "空仓库也应能完成克隆")

        proc = run_publish(*common, "--page", "demo", "--src", str(page), check=True)
        self.assertIn("[push] 已推送", proc.stdout, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"本次页面: https://[^\s]+/demo/")

        # 远端（裸仓库）应包含页面与根导航页
        tree = self.git("ls-tree", "-r", "--name-only", "master", cwd=self.remote).stdout.split()
        self.assertIn("demo/index.html", tree)
        self.assertIn("demo/assets/logo.svg", tree)
        self.assertIn("index.html", tree)
        nav = self.git("show", "master:index.html", cwd=self.remote).stdout
        self.assertIn("<h1>Git 站</h1>", nav)
        self.assertIn('href="demo/index.html">Git 演示页</a>', nav)

        proc = run_publish(*common, "--list", check=True)
        self.assertIn("- /demo/ -> ", proc.stdout)

        # 内容未变时不应产生新提交
        before = self.git("rev-parse", "master", cwd=self.remote).stdout
        proc = run_publish(*common, "--update-index", check=True)
        self.assertIn("无变更", proc.stdout)
        after = self.git("rev-parse", "master", cwd=self.remote).stdout
        self.assertEqual(before, after)

        proc = run_publish(*common, "--remove", "demo", check=True)
        self.assertIn("[push] 已推送", proc.stdout, proc.stdout + proc.stderr)
        tree = self.git("ls-tree", "-r", "--name-only", "master", cwd=self.remote).stdout.split()
        self.assertNotIn("demo/index.html", tree)


class TestValidation(Sandbox):
    def test_missing_config_points_to_init(self):
        proc = run_publish("--config", str(self.root / "nope.json"), "--list")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("请先运行 --init", proc.stdout + proc.stderr)

    def _init_git(self):
        self.remote = self.root / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", "-b", "master", str(self.remote)], check=True,
                       capture_output=True, env=child_env())
        run_publish("--config", str(self.config), "--init", "--repo-url", str(self.remote), "--provider", "gitcode",
                    "--branch", "master", "--clone-dir", str(self.root / "clone"), check=True)

    def test_invalid_slug_rejected(self):
        self._init_git()
        page = make_page(self.root)
        for bad in ("Demo", "-demo", "demo_", "a" * 65, "中文"):
            # 以 - 开头的值用 --page=<v> 形式传，否则 argparse 会把它当成选项
            proc = run_publish("--config", str(self.config), f"--page={bad}", "--src", str(page))
            self.assertNotEqual(proc.returncode, 0, bad)
            self.assertIn("非法页面名", proc.stdout + proc.stderr, bad)

    def test_page_requires_src(self):
        self._init_git()
        proc = run_publish("--config", str(self.config), "--page", "demo")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("需要配对 --src", proc.stdout + proc.stderr)

    def test_src_without_index_rejected(self):
        self._init_git()
        (self.root / "noindex").mkdir()
        (self.root / "noindex" / "page.html").write_text("<html></html>", encoding="utf-8")
        proc = run_publish("--config", str(self.config), "--page", "demo", "--src", str(self.root / "noindex"))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("缺少 index.html", proc.stdout + proc.stderr)
        proc = run_publish("--config", str(self.config), "--page", "demo", "--src", str(self.root / "missing"))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--src 不存在", proc.stdout + proc.stderr)

    def test_init_requires_all_git_fields(self):
        proc = run_publish("--config", str(self.config), "--init", "--repo-url", "x", "--provider", "gitcode")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("--init 需要 --repo-url --provider --branch --clone-dir", proc.stdout + proc.stderr)


class TestPublicUrl(unittest.TestCase):
    def cfg(self, **kw):
        base = {"provider": "gitcode", "repo_url": "https://gitcode.com/alice/site.git", "branch": "main", "clone_dir": "x"}
        base.update(kw)
        return base

    def test_owner_and_repo_parsed_from_url(self):
        self.assertEqual(publish_mod.public_url(self.cfg(), "demo"), "https://alice.gitcode.io/site/demo/")

    def test_provider_templates_and_explicit_override(self):
        self.assertEqual(publish_mod.public_url(self.cfg(provider="github", repo_url="git@github.com:bob/pages.git")),
                         "https://bob.github.io/pages/")
        self.assertEqual(publish_mod.public_url(self.cfg(owner="carol", repo="dp")), "https://carol.gitcode.io/dp/")
        self.assertEqual(publish_mod.public_url(self.cfg(provider="edgeone", custom_domain="https://d.example.com")),
                         "https://d.example.com/")

    def test_agentr_pages_uses_gateway(self):
        self.assertEqual(publish_mod.public_url({"provider": "agentr-pages", "gateway_base": "http://h:1/"}, "nav"),
                         "http://h:1/api/node/pages/nav/")

    def test_valid_slug(self):
        # 规则（与 publish.valid_slug 的文档一致）：小写字母/数字/短横线，1~64 位，字母或数字开头；结尾不限制
        for good in ("a", "demo", "a-b-c9", "a-", "a" * 64):
            self.assertTrue(publish_mod.valid_slug(good), good)
        for bad in ("", "-a", "A", "a_b", "a" * 65, "中", "a b", "a.b"):
            self.assertFalse(publish_mod.valid_slug(bad), bad)


if __name__ == "__main__":
    unittest.main()
