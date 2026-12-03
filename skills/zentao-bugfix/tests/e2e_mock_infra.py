#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mock 基础设施（测试专用）：禅道 HTTP mock、dws 通知替身、临时 Git 项目夹具、CLI 调用。

被 tests/test_e2e_mock.py 使用；纯标准库，不联网。
"""
import io
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

SKILL_DIR = Path(__file__).resolve().parents[1]
BUGFIX = SKILL_DIR / "scripts" / "bugfix.py"
LISTENER = SKILL_DIR / "scripts" / "dingtalk_listen.py"
STUB_AGENT = SKILL_DIR / "tests" / "e2e_stub_agent.py"
PR_STUB = SKILL_DIR / "tests" / "e2e_pr_stub.py"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
ENV = dict(os.environ, PYTHONUTF8="1")

DWS_STUB = r'''#!/usr/bin/env python3
"""dws 替身：按子命令返回监听器期望的 JSON（auth status / messages-send / query-send-status）。"""
import json, sys
args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    print(json.dumps({"authenticated": True, "user_id": "u1", "corp_id": "c1"}))
elif args[:2] == ["chat", "+messages-send"]:
    print(json.dumps({"success": True, "sendReceipt": {"openTaskId": "task-1"}}))
elif args[:2] == ["chat", "+messages-query-send-status"]:
    print(json.dumps({"success": True, "result": {"sendStatus": "SUCCESS"}, "messageRef": {"id": "m1"}}))
else:
    print(json.dumps({"success": True}))
'''


def git(repo, *args):
    p = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode:
        raise AssertionError("git %s 失败: %s" % (args[:2], p.stderr))
    return p.stdout.strip()


class MockZentao:
    """禅道 mock：bugs = {id: {"title", "steps", "resolution", "status", "comments": [...], "fail": bool}}。"""

    def __init__(self, bugs):
        self.bugs = bugs
        self.requests = []
        self.server = None

    def __enter__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _json(self, obj, status=200):
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _bytes(self, data, ctype):
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                outer.requests.append(("POST", self.path))
                if self.path.startswith("/api.php/v1/tokens"):
                    self._json({"token": "mock-token", "life": 3600})
                elif self.path.startswith("/user-login.json"):
                    self._json({"status": "success", "data": "ok"})
                else:
                    self._json({"error": "not found"}, 404)

            def do_GET(self):
                outer.requests.append(("GET", self.path))
                u = urlsplit(self.path)
                path, query = u.path, parse_qs(u.query)
                if path == "/api.php/v1/bugs":
                    limit = int((query.get("limit") or ["100"])[0])
                    active = [{"id": k, "title": v.get("title", ""), "resolution": v.get("resolution") or ""}
                              for k, v in outer.bugs.items() if v.get("status", "active") == "active"]
                    return self._json({"bugs": active[:limit], "total": len(active)})
                if path.startswith("/api.php/v1/bugs/"):
                    bug_id = path.rsplit("/", 1)[-1]
                    if not self.headers.get("Token"):
                        return self._json({"error": "unauthorized"}, 401)
                    bug = outer.bugs.get(bug_id)
                    if bug is None:
                        return self._json({"error": "not found"}, 404)
                    if bug.get("fail"):
                        return self._json({"error": "boom"}, 500)
                    return self._json(dict(bug, id=bug_id))
                if path == "/api-getsessionid.json":
                    return self._json({"status": "success", "data": json.dumps({"sessionID": "mock-sid"})})
                if path.startswith("/bug-view-") and path.endswith(".json"):
                    bug_id = path[len("/bug-view-"):-len(".json")]
                    bug = outer.bugs.get(bug_id)
                    if bug is None or bug.get("fail"):
                        return self._json({"status": "fail", "data": ""}, 500)
                    actions = {str(i + 1): a for i, a in enumerate(bug.get("comments") or [])}
                    return self._json({"status": "success", "data": json.dumps(
                        {"bug": dict(bug, id=bug_id), "actions": actions}, ensure_ascii=False)})
                if path.startswith("/file-read-"):
                    return self._bytes(PNG, "image/png")
                if path == "/skill.zip":
                    buf = io.BytesIO()
                    with zipfile.ZipFile(buf, "w") as z:
                        z.writestr("README", "empty mock")
                    return self._bytes(buf.getvalue(), "application/zip")
                return self._json({"error": "not found"}, 404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = "http://127.0.0.1:%d" % self.server.server_address[1]
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()


def make_bug(title, steps="<p>重现步骤</p>", resolution="", comments=None, fail=False, status="active"):
    return {"title": title, "steps": steps, "resolution": resolution, "status": status, "severity": "3", "pri": "3",
            "type": "codeerror", "openedBy": {"realname": "测试"}, "assignedTo": {"realname": "开发"},
            "comments": comments or [], "fail": fail}


class Fixture:
    """临时目录：目标仓库 repo(main)、绑定工作区 dev(feature/order)、bare 远程、监听工作区。"""

    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zentao_e2e_")).resolve()
        self.repo = self.tmp / "repo"
        self.dev = self.tmp / "dev"
        self.remote = self.tmp / "remote.git"
        self.listener = self.tmp / "listener"
        self.listener.mkdir()
        self.remote.mkdir()
        git(self.remote, "init", "--bare", "-b", "main", str(self.remote))
        for ws, branch in ((self.repo, "main"), (self.dev, "feature/order")):
            ws.mkdir()
            git(ws, "init", "-b", branch)
            git(ws, "config", "user.name", "Test")
            git(ws, "config", "user.email", "test@example.test")
            (ws / "a.txt").write_text("a\n", encoding="utf-8")
            (ws / "b.txt").write_text("b\n", encoding="utf-8")
            git(ws, "add", ".")
            git(ws, "commit", "-m", "initial")
            git(ws, "remote", "add", "origin", str(self.remote))
            git(ws, "push", "-q", "-u", "origin", branch)
        self.dws = self._make_dws()

    def _make_dws(self):
        stub_py = self.tmp / "dws_stub.py"
        stub_py.write_text(DWS_STUB, encoding="utf-8")
        if os.name == "nt":
            cmd = self.tmp / "dws.cmd"
            cmd.write_text('@echo off\r\n"%s" "%s" %%*\r\n' % (sys.executable, stub_py), encoding="utf-8")
            return str(cmd)
        sh = self.tmp / "dws"
        sh.write_text('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, stub_py), encoding="utf-8")
        sh.chmod(0o755)
        return str(sh)

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def env_file(self, project=None):
        return Path(project or self.repo) / ".agents" / "runtime" / ".env"

    def write_env(self, kv, project=None):
        p = self.env_file(project)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("".join("%s=%s\n" % (k, v) for k, v in kv.items()), encoding="utf-8")
        return p

    def base_env(self, zentao_url, **extra):
        kv = {"ZENTAO_BASE_URL": zentao_url, "ZENTAO_ACCOUNT": "tester", "ZENTAO_PASSWORD": "secret",
              "WT_INIT_SKILL_ZIP_URL": zentao_url + "/skill.zip"}
        kv.update(extra)
        # 预置提示词目录树缓存（空），避免 wt-init 访问 GitHub：全程不联网。
        cache = self.repo / ".agents" / "runtime" / "zentao-bugfix" / "cache" / "wt-init"
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "prompt-tree.json").write_text(json.dumps(
            {"root": "04.Agent开发/04.记忆与自进化/02.提示词案例", "entries": []}, ensure_ascii=False), encoding="utf-8")
        return self.write_env(kv)

    def write_rules(self, rules, project=None):
        p = Path(project or self.repo) / ".agents" / "runtime" / ".config" / "zentao-bugfix" / "config.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"rules": rules}, ensure_ascii=False, indent=2), encoding="utf-8")
        return p

    def order_rule(self, auto_pr=True):
        return [{"name": "订单", "match": {"title_contains": "Order"}, "workspace": str(self.dev),
                 "target_branch": "feature/order", "auto_pr": auto_pr}]

    def cli(self, args, cwd=None, env_extra=None):
        p = subprocess.run([sys.executable, str(BUGFIX), *args], cwd=str(cwd or self.repo), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", env=dict(ENV, **(env_extra or {})))
        return p.returncode, p.stdout, p.stderr

    def listen(self, args, env_extra=None):
        env = dict(ENV, DWS_PATH=self.dws, **(env_extra or {}))
        p = subprocess.run([sys.executable, str(LISTENER), *args], cwd=str(self.listener), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", env=env)
        return p.returncode, p.stdout, p.stderr

    def stub(self, workspace, report_dir, mode, bug, env_extra=None):
        env = dict(ENV, **(env_extra or {}))
        p = subprocess.run([sys.executable, str(STUB_AGENT), "--project", str(self.repo), "--workspace", str(workspace),
                            "--report-dir", str(report_dir), "--mode", mode, "--bug", str(bug)],
                           cwd=str(self.repo), capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        if p.returncode:
            raise AssertionError("替身 Agent 失败:\n%s" % (p.stderr or p.stdout)[-1500:])
        return p.stdout

    def bare_branches(self):
        return git(self.remote, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()

    def worktrees(self):
        return sorted(p.name for p in self.tmp.iterdir() if p.is_dir() and p.name.startswith("bugfix_"))


_KEY = re.compile(r"^[A-Z][A-Z0-9_]*$")


def kv(stdout):
    """解析 CLI 的 KEY=VALUE 行（重复键取最后一个）。"""
    out = {}
    for line in stdout.splitlines():
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        if _KEY.match(key):
            out[key] = value
    return out
