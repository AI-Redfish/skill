#!/usr/bin/env python3
"""Routing, persistent reservations and per-bug commits (standard library only)."""
from contextlib import contextmanager, ExitStack
import hashlib
import importlib.util
import html
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import uuid
import webbrowser
from datetime import datetime


_reports_spec = importlib.util.spec_from_file_location("report_html", Path(__file__).with_name("report_html.py"))
_reports = importlib.util.module_from_spec(_reports_spec)
_reports_spec.loader.exec_module(_reports)


class RouteError(RuntimeError):
    pass


class Busy(RouteError):
    pass


def git(repo, *args, env=None, input=None):
    # CREATE_NO_WINDOW：监听器等无控制台父进程内调用时，避免每次 git 新建可见控制台（黑窗闪现）。
    p = subprocess.run(["git", *args], cwd=str(repo), env=env, input=input,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       creationflags=0x08000000 if os.name == "nt" else 0)
    if p.returncode:
        raise RouteError(p.stderr.decode("utf-8", "replace").strip()[:1000])
    return p.stdout


def text(repo, *args):
    return git(repo, *args).decode("utf-8", "replace").strip()


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def root(project):
    return Path(project).resolve() / ".agents" / "runtime" / "zentao-bugfix"


def record_path(project, bug_id):
    if not re.fullmatch(r"[0-9]+", str(bug_id)):
        raise RouteError("Bug ID 必须为数字")
    return root(project) / "runs" / (str(bug_id) + ".json")


def load_record(project, bug_id):
    p = record_path(project, bug_id)
    return read(p) if p.is_file() else None


def workspace_path(value, project):
    # Accept Windows routes from a WSL listener; relative paths anchor to project.
    value = value.replace("\\", "/")
    if os.name != "nt" and re.match(r"^[A-Za-z]:/", value):
        value = "/mnt/" + value[0].lower() + value[2:]
    p = Path(value)
    return (p if p.is_absolute() else Path(project) / p).resolve()


# ---------------------------------------------------------------- 配置层（.env + config.json）

# 键值配置：<项目>/.agents/runtime/.env；结构化分流规则：<项目>/.agents/runtime/.config/zentao-bugfix/config.json。
# 旧的 <项目>/.agents/runtime/zentao-bugfix/routes.json 自 2.13.0 起不再读取，只检测并提示手工迁移。
REQUIRED_IGNORES = (".agents/out/", ".agents/runtime/.env", ".agents/runtime/.config/", ".agents/runtime/profiles/")
SKILL_DIR_NAME = "zentao-bugfix"


def env_path(project):
    return Path(project).resolve() / ".agents" / "runtime" / ".env"


def rules_path(project):
    return Path(project).resolve() / ".agents" / "runtime" / ".config" / SKILL_DIR_NAME / "config.json"


def legacy_config_path(project):
    return root(project) / "routes.json"


def tmp_root(project):
    """临时文件目录（规则 11）：<项目>/.agents/out/YYYYMMDD/zentao-bugfix/tmp/，不落系统 TEMP。
    非 git 托管（.agents/out/ 已在 REQUIRED_IGNORES），参与 15 天清理；目录不存在时创建。"""
    p = (Path(project).resolve() / ".agents" / "out" / datetime.now().strftime("%Y%m%d")
         / SKILL_DIR_NAME / "tmp")
    p.mkdir(parents=True, exist_ok=True)
    return p


def legacy_hint(project):
    """旧 routes.json 存在时返回提示（不读取其内容）；不存在返回 None。"""
    p = legacy_config_path(project)
    if not p.exists():
        return None
    return ("检测到旧配置 %s：自 2.13.0 起不再读取。请把 config 中的键值手工迁移到 %s，"
            "把 rules 迁移到 %s（格式 {\"rules\": [...]}），确认后删除旧文件" % (p, env_path(project), rules_path(project)))


def parse_env(text):
    """KEY=VALUE 每行一键；# 注释；值可被成对双引号包裹（与 skill-creator-plus env_utils 兼容）。"""
    result = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        i = line.find("=")
        if i <= 0:
            continue
        key, value = line[:i].strip(), line[i + 1:].strip()
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            value = value[1:-1]
        result[key] = value
    return result


def _env_text(path):
    return Path(path).read_text(encoding="utf-8-sig", errors="replace") if Path(path).is_file() else ""


def load_env_file(path):
    return parse_env(_env_text(path))


def load_env(project):
    return load_env_file(env_path(project))


def upsert_env_file(path, kv):
    """一键一行 upsert，保留其他行与注释；含空格/# 的值加双引号；非 Windows 设 600。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = _env_text(path).splitlines()
    for key, value in kv.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(value, str):
            raise RouteError("配置键必须非空，值必须为字符串")
        target = '%s="%s"' % (key, value) if any(ch in value for ch in " #") else "%s=%s" % (key, value)
        idx = next((i for i, ln in enumerate(lines)
                    if ln.strip() and not ln.strip().startswith("#")
                    and ln.strip().split("=", 1)[0].strip() == key), None)
        if idx is None:
            lines.append(target)
        else:
            lines[idx] = target
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o600)
    return path


def upsert_env(project, kv):
    return upsert_env_file(env_path(project), kv)


def load_config(project):
    """兼容旧调用名：返回 <项目>/.agents/runtime/.env 的键值配置。"""
    return load_env(project)


def load_rules(project):
    """读取分流规则；文件不存在返回 []；结构非法抛 RouteError。"""
    path = rules_path(project)
    if not path.exists():
        return []
    data = read(path)
    if not isinstance(data, dict) or set(data) - {"rules"}:
        raise RouteError("config.json 顶层只支持 rules 数组；键值配置请写入 .agents/runtime/.env")
    rules = data.get("rules", [])
    if not isinstance(rules, list):
        raise RouteError("config.json 的 rules 必须为数组")
    return rules


def ensure_gitignore(project):
    """首次执行守卫：.gitignore 缺 .agents/out/ 与环境信息目录的忽略项则追加；返回本次追加项。"""
    gi = Path(project) / ".gitignore"
    lines = gi.read_text(encoding="utf-8-sig", errors="replace").splitlines() if gi.is_file() else []
    present = {ln.strip().rstrip("/") for ln in lines}
    if ".agents" in present:
        return []
    missing = [e for e in REQUIRED_IGNORES if e.rstrip("/") not in present]
    if missing:
        with gi.open("a", encoding="utf-8") as f:
            f.write(("\n" if lines and lines[-1].strip() else "") + "# zentao-bugfix: 本地运行时数据与环境信息，不纳入 Git\n")
            f.write("\n".join(missing) + "\n")
    return missing


def select(project, bug_id, title):
    path = rules_path(project)
    if not path.exists():
        return {"mode": "worktree", "reason": "未配置分流规则"}
    data = {"rules": load_rules(project)}
    exact, fuzzy = [], []
    for rule in data.get("rules", []):
        if not isinstance(rule, dict) or set(rule) - {"name", "match", "workspace", "target_branch", "auto_pr"}:
            raise RouteError("无效规则或未知配置字段")
        if "auto_pr" in rule and not isinstance(rule["auto_pr"], bool):
            raise RouteError("规则 auto_pr 必须为布尔值 true/false")
        match = rule.get("match")
        if not isinstance(match, dict) or len(match) != 1 or next(iter(match)) not in ("bug_id", "title_contains"):
            raise RouteError("每条规则只能使用 bug_id 或 title_contains 其中一种条件")
        key, value = next(iter(match.items()))
        if not isinstance(value, str) or not value.strip():
            raise RouteError("匹配值必须为非空字符串")
        if key == "bug_id" and not re.fullmatch(r"[0-9]+", value):
            raise RouteError("规则 bug_id 必须为数字字符串")
        for field in ("workspace", "target_branch"):
            if not isinstance(rule.get(field), str) or not rule[field].strip():
                raise RouteError("规则缺少 " + field)
        if key == "bug_id" and value == str(bug_id):
            exact.append(rule)
        if key == "title_contains" and value.casefold() in str(title).casefold():
            fuzzy.append(rule)
    hits = exact or fuzzy
    if not hits:
        return {"mode": "worktree", "reason": "未命中任何规则"}
    targets = {(os.path.normcase(str(workspace_path(r["workspace"], project))), r["target_branch"]) for r in hits}
    if len(targets) != 1:
        return {"mode": "worktree", "reason": "同一优先级规则命中不同目标，回退独立 worktree", "rules": hits}
    return {"mode": "inplace", "workspace": str(workspace_path(hits[0]["workspace"], project)),
            "branch": hits[0]["target_branch"], "rules": hits,
            # 同目标多条规则的 auto_pr 不一致时，以第一条命中的规则为准（bug_id 优先于标题）。
            "auto_pr": hits[0].get("auto_pr"),
            "reason": "bug_id 精确匹配" if exact else "标题包含关键字（忽略大小写）"}


def open_report(path):
    if os.name == "nt":
        os.startfile(str(path))
        return True
    if str(path).startswith("/mnt/") and shutil.which("powershell.exe"):
        win = subprocess.check_output(["wslpath", "-w", str(path)], text=True).strip()
        # EncodedCommand avoids shell interpolation of the path.
        import base64
        script = "Start-Process -FilePath '" + win.replace("'", "''") + "'"
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        subprocess.run(["powershell.exe", "-NoProfile", "-EncodedCommand", encoded], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                       creationflags=0x08000000)
        return True
    return webbrowser.open(path.as_uri())


def error_report(current, bug_id, title, route, reason, base_url=""):
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
    path = root(current) / str(bug_id) / "errors" / run_id / "report.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    # URLs with credentials/query strings are never included in the report.
    from urllib.parse import urlsplit, urlunsplit
    u = urlsplit(base_url)
    host = u.hostname or ""
    if ":" in host:
        host = "[" + host + "]"
    try:
        if u.port:
            host += ":" + str(u.port)
    except ValueError:
        host = ""
    url = urlunsplit((u.scheme, host, u.path.rstrip("/") + "/bug-view-%s.html" % bug_id, "", "")) if u.scheme in ("http", "https") else ""
    rows = {"Bug ID": bug_id, "禅道标题": title, "匹配依据": route.get("reason", ""),
            "命中规则": json.dumps(route.get("rules", []), ensure_ascii=False),
            "目标工作区": route.get("workspace", ""), "目标分支": route.get("branch", ""),
            "异常原因": reason, "处理结果": "未开始修复；未创建 worktree；未提交代码。待重试。",
            "恢复方法": "修正 config.json 规则或准备目标工作区及分支，然后执行 retry 或重新发送该 Bug 的通知。"}
    body = "".join("<tr><th>%s</th><td>%s</td></tr>" % (html.escape(str(k)), html.escape(str(v))) for k, v in rows.items())
    path.write_text('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>Bug #%s 工作区异常</title>'
                    '<style>body{font:16px sans-serif;max-width:1000px;margin:40px auto;padding:0 20px}table{border-collapse:collapse;width:100%%}th,td{border:1px solid #ddd;padding:12px;text-align:left;overflow-wrap:anywhere}th{width:140px}h1{color:#b42318}</style>'
                    '<h1>Bug #%s 工作区异常</h1><table>%s</table>%s</html>' %
                    (html.escape(str(bug_id)), html.escape(str(bug_id)), body,
                     '<p><a href="%s">查看禅道 Bug</a></p>' % html.escape(url, quote=True) if url else ''), encoding="utf-8")
    result = {"ok": False, "status": "workspace_error", "bug_id": str(bug_id), "html_report": str(path),
              "error": reason, "route": route}
    try:
        result["browser_opened"] = bool(open_report(path))
        if not result["browser_opened"]:
            result["browser_error"] = "默认浏览器未能打开报告"
    except Exception as exc:
        result.update(browser_opened=False, browser_error=str(exc)[:300])
    save(path.with_suffix(".json"), result)
    return result


def validate_workspace(route):
    p = Path(route["workspace"])
    if not p.is_dir():
        raise RouteError("指定工作区不存在或不是目录: " + str(p))
    top = Path(text(p, "rev-parse", "--show-toplevel")).resolve()
    if top != p:
        raise RouteError("指定路径不是 Git 工作区根目录")
    branch = text(p, "branch", "--show-current")
    if branch != route["branch"]:
        raise RouteError("当前分支 %s 与指定分支 %s 不一致" % (branch or "detached HEAD", route["branch"]))
    gd = Path(text(p, "rev-parse", "--absolute-git-dir"))
    if any((gd / n).exists() for n in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG")):
        raise RouteError("工作区正在合并、变基或其他 Git 操作中")
    return p


@contextmanager
def active_execution(record):
    """OS locks release on process death, while persistent reservations remain."""
    with ExitStack() as stack:
        for name in sorted(record.get("locks", [])):
            handle = stack.enter_context(Path(name + ".active").open("a+b"))
            handle.seek(0)
            try:
                content = handle.read(1)
            except OSError as exc:
                # 其他进程已锁住锁字节时，Windows 读取会返回 EACCES（errno 13）。
                # 这是「忙碌」信号，不是未知错误：不回写、不破坏现场。
                raise Busy("当前 Bug 的修复会话仍在运行，等待其结束") from exc
            if not content:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    stack.callback(lambda h=handle: (h.seek(0), msvcrt.locking(h.fileno(), msvcrt.LK_UNLCK, 1)))
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    stack.callback(lambda h=handle: fcntl.flock(h.fileno(), fcntl.LOCK_UN))
            except OSError as exc:
                raise Busy("当前 Bug 的修复会话仍在运行，等待其结束") from exc
        yield


def reserve(project, bug_id, route, reuse=False):
    """Atomic persistent locks: retained on failure, released only after completion.

    Multi-key attempts never wait while holding a partial reservation.
    """
    p = validate_workspace(route)
    common = Path(text(p, "rev-parse", "--git-common-dir"))
    common = (p / common).resolve() if not common.is_absolute() else common.resolve()
    keys = ["branch:" + route["branch"], "workspace:" + os.path.normcase(str(p))]
    locks = [common / "zentao-bugfix-locks" / hashlib.sha256(k.encode()).hexdigest() for k in keys]
    record = load_record(project, bug_id)
    if reuse and record and record.get("locks"):
        with active_execution(record):
            pass
    token = record["run_id"] if reuse and record and record.get("mode") == "inplace" else uuid.uuid4().hex
    owner = {"bug_id": str(bug_id), "project": str(Path(project).resolve()), "run_id": token}
    created = []
    try:
        for lock in locks:
            lock.parent.mkdir(parents=True, exist_ok=True)
            try:
                lock.mkdir()
            except FileExistsError:
                try:
                    same = reuse and read(lock / "owner.json") == owner
                except (OSError, ValueError):
                    same = False
                if not same:
                    raise Busy("分支或工作区被占用，等待前一 Bug 完成: " + str(lock))
            else:
                created.append(lock)
                save(lock / "owner.json", owner)
        with active_execution({"locks": [str(lock) for lock in locks]}):
            pass
    except Exception:
        for lock in created:
            shutil.rmtree(lock)
        raise
    return token, [str(lock) for lock in locks]


def release(record):
    for name in record.get("locks", []):
        p = Path(name)
        if p.exists() and read(p / "owner.json").get("run_id") == record["run_id"]:
            shutil.rmtree(p)


def operational(path):
    return path == ".agents" or path.startswith(".agents/")


def snapshot(repo):
    # Include staged/unstaged bytes, untracked files, deletions and symlinks.
    names = set(os.fsdecode(n) for n in git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split(b"\0") if n)
    names.update(os.fsdecode(n) for n in git(repo, "diff", "--name-only", "-z", "HEAD").split(b"\0") if n)
    index = {}
    for item in git(repo, "ls-files", "--stage", "-z").split(b"\0"):
        if item:
            header, name = item.split(b"\t", 1)
            index.setdefault(os.fsdecode(name), []).append(header.decode("ascii"))
    entries = {}
    for name in sorted(names):
        if operational(name):
            continue
        p = Path(repo) / name
        if p.is_symlink():
            content = b"link:" + os.fsencode(os.readlink(p))
        elif p.is_file():
            content = p.read_bytes()
        elif not p.exists():
            content = b"deleted:"
        else:
            content = ("directory:" + repr(index.get(name))).encode()
        entries[name] = {"sha256": hashlib.sha256(content).hexdigest(),
                         "mode": p.lstat().st_mode if p.exists() or p.is_symlink() else 0,
                         "index": index.get(name, [])}
    dirty = set(os.fsdecode(n) for n in git(repo, "diff", "--cached", "--name-only", "-z").split(b"\0") if n)
    dirty.update(os.fsdecode(n) for n in git(repo, "diff", "--name-only", "-z").split(b"\0") if n)
    dirty.update(os.fsdecode(n) for n in git(repo, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0") if n)
    return {"head": text(repo, "rev-parse", "HEAD"), "entries": entries,
            "dirty": sorted(n for n in dirty if not operational(n))}


def changed(before, after):
    return sorted(n for n in set(before["entries"]) | set(after["entries"])
                  if before["entries"].get(n) != after["entries"].get(n))


def group_expected_head(project, rec):
    """组模式：组内前一 Bug 必须 finish（committed/no_change），返回当前应有的 HEAD。"""
    head = rec.get("base_head")
    for bug_id in rec.get("group_bugs", []):
        if bug_id == rec["bug_id"]:
            break
        prev = load_record(project, bug_id) or {}
        if prev.get("status") == "committed" and prev.get("commit"):
            head = prev["commit"]
        elif prev.get("status") == "no_change":
            continue
        else:
            raise RouteError("组内必须顺序修复：Bug #%s 尚未 finish（状态 %s），不能开始 Bug #%s" % (
                bug_id, prev.get("status") or "无记录", rec["bug_id"]))
    return head


def ready(project, bug_id):
    rec = load_record(project, bug_id)
    if not rec or rec.get("mode") not in ("inplace", "group"):
        raise RouteError("ready 仅用于绑定工作区或组 worktree")
    p = validate_workspace(rec["route"])
    if rec.get("analysis_sealed"):
        rec["html_reports"] = _reports.render_reports(rec["report_dir"], names=("analysis.md", "solution.md"), require_complete=True)
        save(record_path(project, bug_id), rec)
        return rec
    if rec.get("mode") == "group":
        # 组 worktree 为脚本新建的专用目录：快照在 ready 时采集；要求 HEAD 符合组内提交链且代码干净。
        if text(p, "rev-parse", "HEAD") != group_expected_head(project, rec):
            raise RouteError("组 worktree HEAD 与组内提交链不符（可能被外部修改），禁止开始修复")
        dirty = snapshot(p)
        if dirty["dirty"]:
            raise RouteError("分析文档完成前代码或暂存区已改变，禁止开始修复: %s" % ", ".join(dirty["dirty"][:5]))
        rec["snapshot"] = dirty
    elif snapshot(p) != rec["snapshot"]:
        raise RouteError("分析文档完成前代码或暂存区已改变，禁止开始修复")
    docs = {}
    for name in ("analysis.md", "solution.md"):
        path = Path(rec["report_dir"]) / name
        content = path.read_text(encoding="utf-8") if path.is_file() else ""
        if not content.strip() or "（待填写" in content:
            raise RouteError(name + " 未完成")
        docs[name] = hashlib.sha256(content.encode()).hexdigest()
    html_reports = _reports.render_reports(rec["report_dir"], names=("analysis.md", "solution.md"), require_complete=True)
    rec.update(analysis_sealed=docs, status="repairing", html_reports=html_reports)
    save(record_path(project, bug_id), rec)
    return rec


def finish(project, bug_id, files, check_command, no_change=False):
    rec = load_record(project, bug_id)
    if not rec:
        raise RouteError("先执行 prepare")
    # Serialize even two accidental finish invocations for the same Bug.
    with active_execution({"locks": [name + ".finish" for name in rec.get("locks", [])]}):
        return _finish(project, bug_id, files, check_command, no_change)


def _finish(project, bug_id, files, check_command, no_change=False):
    rec = load_record(project, bug_id)
    if not rec or rec.get("mode") not in ("inplace", "group"):
        raise RouteError("finish 仅用于已 prepare 的绑定工作区或组 worktree")
    if rec.get("status") in ("committed", "no_change"):
        rec["html_reports"] = _reports.render_reports(rec["report_dir"], require_complete=True)
        save(record_path(project, bug_id), rec)
        release(rec)
        return rec
    if not rec.get("analysis_sealed"):
        raise RouteError("必须先执行 ready，证明分析与方案在代码修复之前完成")
    p = validate_workspace(rec["route"])
    # 绑定模式持有持久锁（owner=本次运行）；组模式只用 OS 锁名做串行化，无持久锁目录。
    if rec.get("mode") == "inplace":
        for name in rec["locks"]:
            if read(Path(name) / "owner.json").get("run_id") != rec["run_id"]:
                raise RouteError("工作区锁不属于本次运行")
    report = Path(rec["report_dir"])
    for name in ("analysis.md", "solution.md", "fix-report.md"):
        doc = report / name
        if not doc.is_file() or not doc.read_text(encoding="utf-8").strip() or "（待填写" in doc.read_text(encoding="utf-8"):
            raise RouteError(name + " 尚未完整落盘")
    rec["html_reports"] = _reports.render_reports(report, require_complete=True)
    before = rec["snapshot"]
    for name, digest in rec["analysis_sealed"].items():
        if hashlib.sha256((report / name).read_text(encoding="utf-8").encode()).hexdigest() != digest:
            raise RouteError("分析/方案在 ready 后发生变化；请复核并保留现场，不自动提交")
    if not check_command:
        raise RouteError("必须提供 --check-command 验证命令；禁止绕过验证提交")
    # On Windows preserve backslashes in paths; remove only surrounding quotes.
    cmd = shlex.split(check_command, posix=os.name != "nt")
    if os.name == "nt":
        cmd = [arg[1:-1] if len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in "\"'" else arg for arg in cmd]
    if not cmd:
        raise RouteError("验证命令不能为空")
    result = subprocess.run(cmd, cwd=str(p), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            creationflags=0x08000000 if os.name == "nt" else 0)
    (report / "validation.log").write_bytes(result.stdout)
    rec["validation"] = {"command": cmd, "returncode": result.returncode}
    save(record_path(project, bug_id), rec)
    if result.returncode:
        raise RouteError("验证失败，分支队列暂停；详见 validation.log")
    after = snapshot(p)
    if after["head"] != before["head"]:
        raise RouteError("HEAD 已被外部修改，分支队列暂停")
    touched = changed(before, after)
    if set(touched) & set(before["dirty"]):
        raise RouteError("本次修改与已有开发改动混合，无法自动提交")
    files = list(dict.fromkeys(files))
    for name in files:
        if Path(name).is_absolute() or ".." in Path(name).parts or operational(name) or name.startswith("-") or "\\" in name:
            raise RouteError("提交路径必须为工作区内的相对代码路径: " + name)
    if no_change:
        if touched or files:
            raise RouteError("存在改动，不能声明无需代码修改")
        rec["status"] = "no_change"
    else:
        if not files or set(touched) != set(files):
            raise RouteError("--files 必须准确列出本次全部变更；禁止遗漏或夹带其他文件")
        env = os.environ.copy()
        index_fd, index_name = tempfile.mkstemp(prefix="zentao-index-", dir=str(Path(text(p, "rev-parse", "--absolute-git-dir"))))
        os.close(index_fd)
        os.unlink(index_name)
        env["GIT_INDEX_FILE"] = index_name
        try:
            git(p, "read-tree", "HEAD", env=env)
            git(p, "add", "--", *files, env=env)
            staged = {os.fsdecode(n) for n in git(p, "diff", "--cached", "--name-only", "-z", env=env).split(b"\0") if n}
            if staged != set(files):
                raise RouteError("暂存变更与本次 Bug 文件清单不一致")
            # Detect concurrent writes between validation and staging.
            if snapshot(p) != after:
                raise RouteError("验证后检测到外部修改，停止提交")
            validate_workspace(rec["route"])
            title = str(rec.get("title", "")).replace("\n", " ").replace("\r", " ")[:150]
            git(p, "commit", "-m", "fix(zentao): 修复 Bug #%s %s" % (bug_id, title), env=env)
            commit = text(p, "rev-parse", "HEAD")
            rec.update(commit=commit, status="commit_created")
            save(record_path(project, bug_id), rec)
            if text(p, "rev-parse", "HEAD^") != before["head"]:
                raise RouteError("提交父节点不符，队列暂停")
            committed = {os.fsdecode(n) for n in git(p, "diff", "HEAD^", "HEAD", "--name-only", "-z").split(b"\0") if n}
            if committed != set(files):
                raise RouteError("Git hook 改变提交文件清单，队列暂停")
            # Update only the initially clean selected paths in the real index.
            for name in files:
                entry = git(p, "ls-tree", "-z", "HEAD", "--", name)
                if entry:
                    header, _ = entry.rstrip(b"\0").split(b"\t", 1)
                    mode, _, oid = header.decode().split()
                    git(p, "update-index", "--add", "--cacheinfo", mode, oid, name)
                else:
                    git(p, "update-index", "--force-remove", "--", name)
            validate_workspace(rec["route"])
            now = snapshot(p)
            if set(now["dirty"]) != set(before["dirty"]):
                raise RouteError("提交后仍有额外变更，队列暂停")
            if any(now["entries"].get(n) != before["entries"].get(n) for n in before["dirty"]):
                raise RouteError("已有开发改动发生变化，队列暂停")
            rec.update(status="committed", files=files)
        finally:
            Path(index_name).unlink(missing_ok=True)
            Path(index_name + ".lock").unlink(missing_ok=True)
    rec["ok"] = True
    meta = read(report / "meta.json")
    meta.update(status=rec["status"], commit=rec.get("commit"), run_id=rec["run_id"], validation=rec["validation"], analysis_sealed=rec["analysis_sealed"])
    save(report / "meta.json", meta)
    with (report / "fix-report.md").open("a", encoding="utf-8") as f:
        f.write("\n\n## 最终提交结果\n\n状态：%s\n\nCommit：`%s`\n" % (rec["status"], rec.get("commit", "无需代码修改")))
    rec["html_reports"] = _reports.render_reports(report, require_complete=True)
    meta["html_reports"] = rec["html_reports"]
    save(report / "meta.json", meta)
    save(record_path(project, bug_id), rec)
    release(rec)
    return rec


# ---------------------------------------------------------------- 自动发起 Pull Request

# auto_pr 的 config 级配置键（规则内的 auto_pr 布尔字段优先于 config.AUTO_PR）。
AUTO_PR_CONFIG_KEYS = ("AUTO_PR", "AUTO_PR_BASE_BRANCH", "AUTO_PR_REMOTE", "AUTO_PR_CMD", "AUTO_PR_DRAFT")


def _flag(value):
    return str(value or "").strip().lower() in ("on", "true", "1", "yes")


def _pr_included(name):
    """PR 提交范围：排除 .agents/ 运行产物与根 AGENTS.md（worktree 环境初始化安装的模板）。"""
    return not operational(name) and name != "AGENTS.md"


def _pr_pending_files(p):
    """worktree 内待提交的代码变更清单（基于 status --porcelain -z，正确处理重命名）。"""
    fields = git(p, "status", "--porcelain", "-z", "--untracked-files=all").decode("utf-8", "replace").split("\0")
    names, i = [], 0
    while i < len(fields):
        entry = fields[i]
        i += 1
        if len(entry) < 4:
            continue
        status, name = entry[:2], entry[3:]
        if status[0] in "RC" and i < len(fields):
            i += 1  # 重命名条目后跟随一个表示原始路径的额外 NUL 字段
        if _pr_included(name):
            names.append(name)
    return names


def _pr_bug_meta(report):
    """从报告目录的 bug.md 提取标题与链接（worktree 运行记录不保存标题）。"""
    title, link = "", ""
    bug_md = Path(report) / "bug.md"
    if bug_md.is_file():
        content = bug_md.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"\*\*标题\*\*: (.+)", content)
        if m:
            title = m.group(1).strip()
        m = re.search(r"\*\*Bug 链接\*\*: (\S+)", content)
        if m:
            link = m.group(1).strip()
    return title, link


def _pr_body(report, bug_id, title, link):
    lines = ["## 关联 Bug", "", "- #%s %s" % (bug_id, title or "-")]
    if link:
        lines.append("- 链接：%s" % link)
    fix = (Path(report) / "fix-report.md") if report else None
    content = re.sub(r"\n{3,}", "\n\n", fix.read_text(encoding="utf-8", errors="replace")).strip() if fix and fix.is_file() else ""
    if content:
        lines += ["", "## 修复报告（节选）", "", content[:3500]]
    return "\n".join(lines) + "\n"


def _pr_backend_command(p, cfg, remote, head, base, title, body_path, body_text, draft):
    """确定创建 PR 的命令：AUTO_PR_CMD 模板 > GitHub 远程用 gh > GitLab 远程用 glab。"""
    tmpl = str(cfg.get("AUTO_PR_CMD", "") or "").strip()
    if tmpl:
        filled = tmpl
        for key, value in (("{head}", head), ("{base}", base or ""), ("{title}", title),
                           ("{body_file}", body_path), ("{body}", body_text),
                           ("{remote}", remote), ("{draft}", "--draft" if draft else "")):
            filled = filled.replace(key, value)
        cmd = shlex.split(filled, posix=os.name != "nt")
        if os.name == "nt":
            cmd = [arg[1:-1] if len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in "\"'" else arg for arg in cmd]
        if cmd:
            return cmd, "custom"
    try:
        url = text(p, "remote", "get-url", remote).lower()
    except RouteError:
        url = ""
    if "github" in url and shutil.which("gh"):
        cmd = ["gh", "pr", "create", "--title", title, "--body-file", body_path, "--head", head]
        if base:
            cmd += ["--base", base]
        if draft:
            cmd.append("--draft")
        return cmd, "gh"
    if "gitlab" in url and shutil.which("glab"):
        cmd = ["glab", "mr", "create", "--title", title, "--description", body_text, "--source-branch", head]
        if base:
            cmd += ["--target-branch", base]
        if draft:
            cmd.append("--draft")
        return cmd, "glab"
    raise RouteError("无法确定 PR 创建方式：远程不是 GitHub/GitLab 或未安装 gh/glab；"
                     "其他平台请配置 config AUTO_PR_CMD 命令模板"
                     "（占位符 {head} {base} {title} {body} {body_file} {remote} {draft}）")


def _push_and_create_pr(p, cfg, remote, branch, pr_base, pr_title, body, draft, commit, pending=0, dry_run=False):
    """推送分支并创建 PR；--dry-run 只打印将执行的命令，不提交、不推送、不创建。
    inplace / worktree 单 Bug 与批量组 PR 共用；永不 force push。"""
    if dry_run:
        fd, body_path = tempfile.mkstemp(suffix=".md", dir=tmp_root(p))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(body)
            cmd, backend = _pr_backend_command(p, cfg, remote, branch, pr_base, pr_title, body_path, body, draft)
        finally:
            Path(body_path).unlink(missing_ok=True)
        return {"status": "dry_run", "backend": backend, "command": cmd, "head": branch,
                "base": pr_base, "remote": remote, "commit": commit, "title": pr_title,
                "pending_files": pending, "draft": draft}
    try:
        git(p, "push", remote, branch)
    except RouteError as exc:
        raise RouteError("推送 %s %s 失败：%s；远端可能有新提交——不要 force push，"
                         "先人工同步分支再重试 create-pr" % (remote, branch, str(exc)[:300]))

    fd, body_path = tempfile.mkstemp(suffix=".md", dir=tmp_root(p))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        cmd, backend = _pr_backend_command(p, cfg, remote, branch, pr_base, pr_title, body_path, body, draft)
        proc = subprocess.run(cmd, cwd=str(p), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              creationflags=0x08000000 if os.name == "nt" else 0)
    finally:
        Path(body_path).unlink(missing_ok=True)
    output = proc.stdout.decode("utf-8", "replace")
    if proc.returncode:
        if "already exists" in output.lower():
            return {"status": "exists", "backend": backend, "head": branch, "base": pr_base,
                    "remote": remote, "commit": commit, "note": "该分支已有 PR，未重复创建"}
        return {"status": "failed", "backend": backend, "error": output.strip()[-800:],
                "head": branch, "base": pr_base, "remote": remote, "commit": commit,
                "note": "PR 未创建；修复提交不受影响，处理后可重跑 create-pr"}
    url = ""
    m = re.search(r"https?://[^\s\"'<>()]+", output)
    if m:
        url = m.group(0)
    tail = url.rstrip("/").rsplit("/", 1)[-1]
    return {"status": "created", "backend": backend, "url": url,
            "number": tail if tail.isdigit() else "", "head": branch, "base": pr_base,
            "remote": remote, "commit": commit, "draft": draft}


def create_pr(project, bug_id, force=False, base=None, dry_run=False, title_override=None):
    """修复完成后推送分支并创建 PR（规则 auto_pr 或 config AUTO_PR 开启时）。

    - inplace：要求该 Bug 已 finish 成功提交；推送绑定分支并从其向目标分支发起 PR；
    - worktree：先把全部代码变更（不含 .agents/ 与根 AGENTS.md）以标准提交信息
      提交到修复分支，再推送 bugfix 分支并发起 PR；
    - 永不 force push、不改禅道状态；PR 失败不回滚已产生的修复提交。
    """
    rec = load_record(project, bug_id)
    if not rec:
        raise RouteError("先执行 prepare")
    if rec.get("pr") and rec["pr"].get("url") and not force:
        return dict(rec["pr"], status="exists")
    route = rec.get("route") if isinstance(rec.get("route"), dict) else {}
    try:
        cfg = load_env(project)
    except (RouteError, OSError, ValueError):
        cfg = {}
    # 生效优先级：命中规则的 auto_pr 布尔值 > config.AUTO_PR（默认关闭）。
    explicit = route.get("auto_pr")
    enabled = explicit if isinstance(explicit, bool) else _flag(cfg.get("AUTO_PR"))
    if not force and not enabled:
        raise RouteError("auto_pr 未开启：命中规则的 auto_pr 与 config AUTO_PR 都未启用；"
                         "确认要发起 PR 时用 --force")
    mode = rec.get("mode")
    report = Path(rec["report_dir"]) if rec.get("report_dir") else None
    if mode == "inplace":
        if rec.get("status") != "committed" or not rec.get("commit"):
            raise RouteError("绑定模式需先成功 finish 提交，才能发起 PR")
        p = validate_workspace(route)
        branch = rec.get("branch") or route.get("branch", "")
        commit = rec["commit"]
        pending = []
    elif mode == "worktree":
        p = Path(rec.get("workspace") or "")
        if not p.is_dir() or text(p, "rev-parse", "--is-inside-work-tree") != "true":
            raise RouteError("worktree 不可用: %s" % p)
        branch = rec.get("branch") or text(p, "branch", "--show-current")
        pending = _pr_pending_files(p)
        if not dry_run and not pending:
            raise RouteError("worktree 没有待提交的代码变更（.agents/ 与根 AGENTS.md 不参与提交）；先完成修复")
        commit = text(p, "rev-parse", "HEAD")
    else:
        raise RouteError("未知运行模式，无法创建 PR")
    # PR 正文取自修复报告；报告必须完整（与 finish 同一门槛），--force 可人工确认跳过。
    if report and not dry_run and not force:
        for name in ("analysis.md", "solution.md", "fix-report.md"):
            doc = report / name
            content = doc.read_text(encoding="utf-8", errors="replace") if doc.is_file() else ""
            if not content.strip() or "（待填写" in content:
                raise RouteError(name + " 尚未完整落盘；先补全报告再发起 PR（--force 可跳过检查）")
    title, link = _pr_bug_meta(report) if report else ("", "")
    short_title = title.replace("\n", " ").replace("\r", " ")[:150]
    pr_title = title_override or "fix(zentao): 修复 Bug #%s %s" % (bug_id, short_title)
    remote = str(cfg.get("AUTO_PR_REMOTE", "") or "").strip()
    if not remote:
        remotes = [l.strip() for l in text(p, "remote").splitlines() if l.strip()]
        if not remotes:
            raise RouteError("仓库未配置 git remote，无法推送分支创建 PR")
        remote = "origin" if "origin" in remotes else remotes[0]
    pr_base = (base or str(cfg.get("AUTO_PR_BASE_BRANCH", "") or "").strip()) or ""
    draft = _flag(cfg.get("AUTO_PR_DRAFT"))
    body = _pr_body(report, bug_id, title, link) if report else ""

    if mode == "worktree" and not dry_run:
        try:
            git(p, "add", "--", *pending)
            git(p, "commit", "-m", "fix(zentao): 修复 Bug #%s %s" % (bug_id, short_title))
        except RouteError as exc:
            raise RouteError("worktree 提交失败：%s；请检查 git 用户配置与现场后重试" % str(exc)[:300])
        commit = text(p, "rev-parse", "HEAD")
    result = _push_and_create_pr(p, cfg, remote, branch, pr_base, pr_title, body, draft, commit, len(pending), dry_run)
    if dry_run:
        return result
    rec["pr"] = result
    if report and report.is_dir():
        try:
            meta_file = report / "meta.json"
            meta = read(meta_file) if meta_file.is_file() else {}
            meta["pr"] = result
            save(meta_file, meta)
            with (report / "fix-report.md").open("a", encoding="utf-8") as f:
                f.write("\n\n## Pull Request\n\n状态：已发起（%s）\n\nPR 链接：%s\n\n分支：`%s` → `%s`（远程 %s，提交 `%s`）\n"
                        % (result.get("backend", ""), result.get("url") or "（未解析到链接，请在平台上查看）", branch,
                           pr_base or "平台默认分支", remote, commit))
            rec["html_reports"] = _reports.render_reports(report, require_complete=not force)
            meta["html_reports"] = rec["html_reports"]
            save(meta_file, meta)
        except (OSError, ValueError) as exc:
            result = dict(result, note="PR 已创建，但报告/meta 更新失败：%s" % str(exc)[:200])
    save(record_path(project, bug_id), rec)
    return result
