#!/usr/bin/env python3
"""Run a registered local service plan. Python 3.10+ and Git; no third-party packages.

    python service_runner.py --workspace DIR --project ID < request.json
    python service_runner.py --workspace DIR --project ID --run-id REQUEST_ID

stdout: one JSON result. Exit 0: successful, 1: incomplete/failed, 2: rejected input or setup.
Adapter protocol and evidence rules: ../references/service-runtime.md.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
from graphlib import CycleError, TopologicalSorter

MAX_JSON = 256 * 1024
MAX_TARGETS = 64
ACTIONS = {"start", "stop", "restart", "build", "status"}
CHECKS = {"process", "port", "startupLog", "registration", "readySignal"}
CODES = {"PORT_CONFLICT", "STALE_PID", "PROCESS_EXITED", "ENVIRONMENT_CONFLICT", "OWNERSHIP_MISMATCH",
         "REGISTRY_UNAVAILABLE", "REGISTRY_UNHEALTHY", "REGISTRY_STALE", "LOG_UNAVAILABLE",
         "REGISTRY_READ_NOT_AUTHORIZED",
         "DEPENDENCY_UNAVAILABLE", "TOOLCHAIN_UNAVAILABLE", "RESOURCE_PRESSURE", "NON_BLOCKING_WARNING",
         "ADAPTER_INCOMPATIBLE", "ARTIFACT_UNKNOWN", "ARTIFACT_STALE", "ARTIFACT_MISSING"}


class Rejected(Exception):
    pass


class AdapterError(Exception):
    pass


def require(ok: bool, code: str) -> None:
    if not ok:
        raise Rejected(code)


def token(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value) is not None


def object_with_keys(data: object, required: set[str], optional: set[str] = frozenset()) -> None:
    require(isinstance(data, dict) and required <= data.keys() <= required | optional, "INVALID_FIELDS")


def version(value: object) -> bool:
    return type(value) is int and value == 1


def number(value: object, low: float, high: float) -> bool:
    return type(value) in (float, int) and low <= value <= high


def token_list(value: object, cap: int = MAX_TARGETS) -> bool:
    return (isinstance(value, list) and len(value) <= cap and all(map(token, value))
            and len(value) == len(set(value)))


def json_data(raw: bytes):
    def unique(pairs):
        data = dict(pairs)
        if len(pairs) != len(data):
            raise ValueError("duplicate JSON key")
        return data

    if len(raw) > MAX_JSON:
        raise ValueError("oversized JSON")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)


def encoded(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode("ascii")


def read_bytes(path: Path, limit: int = MAX_JSON) -> bytes:
    with path.open("rb") as source:
        data = source.read(limit + 1)
    require(len(data) <= limit, "FILE_TOO_LARGE")
    return data


def trusted_path(directory: Path, name: str) -> Path:
    part = Path(name)
    require(bool(part.parts) and not part.anchor and ".." not in part.parts, "UNTRUSTED_PATH")
    path = directory / part
    require(path.resolve() == path, "UNTRUSTED_PATH")
    return path


def git(cwd: Path, *args: str) -> str:
    env = {key: val for key, val in os.environ.items() if not key.upper().startswith("GIT_")}
    try:
        proc = subprocess.run(["git", "--no-optional-locks", *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=4, check=True)
        return proc.stdout.decode("utf-8").strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise Rejected("GIT_REPO_UNVERIFIED") from None


def config_at(runtime: Path) -> tuple[dict, str]:
    path = trusted_path(runtime, "service-runtime.json")
    require(path.is_file(), "NOT_INITIALIZED")
    raw = read_bytes(path)
    conf = json_data(raw)
    object_with_keys(conf, {"schemaVersion", "gitCommonDir", "worktrees", "environments", "adapter", "services",
                            "resourceBudget", "probeIntervalSec", "rpcTimeoutSec"}, {"confirmedDefault", "projectDefault"})
    require(version(conf["schemaVersion"]), "VERSION_UNSUPPORTED")
    require(isinstance(conf["gitCommonDir"], str) and Path(conf["gitCommonDir"]).is_absolute(), "INVALID_REPO")
    trees = conf["worktrees"]
    require(isinstance(trees, dict) and trees and len(trees) <= MAX_TARGETS and all(
        token(k) and isinstance(v, str) and Path(v).is_absolute() for k, v in trees.items()), "INVALID_REPO")
    envs = conf["environments"]
    require(token_list(envs) and envs, "INVALID_ENVIRONMENTS")
    for key in ("confirmedDefault", "projectDefault"):
        require(key not in conf or conf[key] in envs, "ENVIRONMENT_UNCONFIRMED")
    budget = conf["resourceBudget"]
    object_with_keys(budget, {"maxParallel"})
    require(type(budget["maxParallel"]) is int and 1 <= budget["maxParallel"] <= MAX_TARGETS
            and number(conf["probeIntervalSec"], .02, 2) and number(conf["rpcTimeoutSec"], .05, 120),
            "INVALID_BUDGET")
    specs = conf["services"]
    require(isinstance(specs, dict) and 0 < len(specs) <= MAX_TARGETS and all(map(token, specs)), "INVALID_SERVICES")
    for name, spec in specs.items():
        object_with_keys(spec, {"checks", "timeoutSec", "startupUnits", "dependsOn"}, {"buildDependsOn", "buildTimeoutSec"})
        checks = spec["checks"]
        require(token_list(checks) and "process" in checks and set(checks) <= CHECKS
                and number(spec["timeoutSec"], .05, 7200) and number(spec["startupUnits"], .01, 10**9)
                and number(spec.get("buildTimeoutSec", 900), .05, 7200), "INVALID_SERVICE_SPEC")
        for dep in ("dependsOn", "buildDependsOn"):
            refs = spec.get(dep, [])
            require(token_list(refs) and name not in refs and set(refs) <= specs.keys(), "INVALID_DEPENDENCY")
    for key in ("dependsOn", "buildDependsOn"):
        try:
            TopologicalSorter({n: s.get(key, []) for n, s in specs.items()}).prepare()
        except CycleError:
            raise Rejected("DEPENDENCY_CYCLE") from None
    return conf, hashlib.sha256(raw).hexdigest()


def adapter_argv(runtime: Path, conf: dict) -> list[str]:
    adapter = conf["adapter"]
    object_with_keys(adapter, {"executable", "args", "files"})
    exe = adapter["executable"]
    args = adapter["args"]
    files = adapter["files"]
    require(isinstance(exe, str) and Path(exe).is_absolute() and Path(exe).is_file()
            and Path(exe).suffix.lower() not in {".cmd", ".bat"}, "INVALID_ADAPTER_EXECUTABLE")
    require(isinstance(args, list) and len(args) <= 32 and all(isinstance(x, str) and len(x) < 4096 for x in args),
            "INVALID_ADAPTER_ARGS")
    require(isinstance(files, dict) and 0 < len(files) <= 64, "UNPINNED_ADAPTER")
    for name, sha in files.items():
        require(isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{64}", sha), "INVALID_ADAPTER_DIGEST")
        path = trusted_path(runtime, name)
        require(path.is_file() and hashlib.sha256(read_bytes(path, 16 * 1024**2)).hexdigest() == sha,
                "ADAPTER_CHANGED")
    return [exe, *args]


def plan_request(conf: dict, request: dict) -> tuple[dict, dict[str, set[str]], dict[str, set[str]]]:
    object_with_keys(request, {"schemaVersion", "requestId", "action", "worktree", "services"},
                     {"environment", "dependsOn", "rebuild", "registrationRead"})
    require(version(request["schemaVersion"]) and token(request["requestId"]), "INVALID_REQUEST_ID_OR_VERSION")
    action, worktree, names = request["action"], request["worktree"], request["services"]
    require(token(action) and action in ACTIONS and token(worktree) and worktree in conf["worktrees"], "INVALID_ACTION_OR_WORKTREE")
    require(token_list(names) and names and set(names) <= conf["services"].keys(), "UNKNOWN_SERVICE")
    environment = request.get("environment", conf.get("confirmedDefault", conf.get("projectDefault")))
    require(environment in conf["environments"], "ENVIRONMENT_UNCONFIRMED")
    registration_read = request.get("registrationRead", True)
    require(type(registration_read) is bool, "INVALID_REGISTRATION_SCOPE")
    rebuild = request.get("rebuild", False)
    require(type(rebuild) is bool and (not rebuild or action in {"start", "restart"}), "INVALID_BUILD_AUTHORIZATION")
    extra = request.get("dependsOn", {})
    require(isinstance(extra, dict) and set(extra) <= set(names) and all(
        token_list(refs) and set(refs) <= set(names) for refs in extra.values()), "INVALID_DEPENDENCY")
    require(not extra or action in {"start", "restart", "stop"}, "INVALID_DEPENDENCY")
    deps = {n: set(conf["services"][n]["dependsOn"]) | set(extra.get(n, [])) for n in names}
    bdeps = {n: set(conf["services"][n].get("buildDependsOn", [])) for n in names}
    if action in {"start", "restart"}:
        require(all(refs <= set(names) for refs in deps.values()), "DEPENDENCY_NOT_AUTHORIZED")
    if action == "build" or rebuild:
        require(all(refs <= set(names) for refs in bdeps.values()), "BUILD_DEPENDENCY_NOT_AUTHORIZED")
    deps = {n: d & set(names) for n, d in deps.items()}
    try:
        TopologicalSorter(deps).prepare()
    except CycleError:
        raise Rejected("DEPENDENCY_CYCLE") from None
    return {**request, "environment": environment, "rebuild": rebuild, "registrationRead": registration_read}, deps, bdeps


class Adapter:
    def __init__(self, runtime: Path, argv: list[str], context: dict, timeout: float):
        self.context, self.timeout = context, timeout
        self.stdout: queue.Queue = queue.Queue(maxsize=2)
        self.stdin: queue.Queue = queue.Queue(maxsize=1)
        try:
            self.proc = subprocess.Popen(argv, cwd=runtime, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, shell=False)
        except OSError:
            raise AdapterError("ADAPTER_UNAVAILABLE") from None
        self.reader = threading.Thread(target=self.read_loop, daemon=True)
        self.writer = threading.Thread(target=self.write_loop, daemon=True)
        self.reader.start()
        self.writer.start()

    def read_loop(self) -> None:
        try:
            while True:
                data = self.proc.stdout.readline(MAX_JSON + 1)
                self.stdout.put(data, timeout=1)
                if not data or len(data) > MAX_JSON or not data.endswith(b"\n"):
                    return
        except (OSError, ValueError, queue.Full):
            return
        finally:
            self.proc.stdout.close()

    def write_loop(self) -> None:
        try:
            while (data := self.stdin.get()) is not None:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
        except (OSError, ValueError):
            return
        finally:
            try:
                self.proc.stdin.close()
            except OSError:
                pass

    def call(self, op: str, names: list[str], *, timeout: float | None = None, **fields) -> dict:
        msg = {**self.context, "op": op, "services": names, **fields}
        try:
            self.stdin.put_nowait(encoded(msg) + b"\n")
            data = self.stdout.get(timeout=self.timeout if timeout is None else timeout)
            value = json_data(data) if data.endswith(b"\n") else None
            if not isinstance(value, dict) or not isinstance(value.get("services"), dict) or set(value["services"]) != set(names):
                raise ValueError
            if "code" in value and not isinstance(value["code"], str):
                raise ValueError
            return value
        except (queue.Empty, queue.Full):
            raise AdapterError("ADAPTER_TIMEOUT") from None
        except (ValueError, RecursionError):
            raise AdapterError("ADAPTER_PROTOCOL") from None

    def close(self) -> None:
        try:
            self.stdin.put_nowait(None)
        except queue.Full:
            pass
        if self.proc.poll() is None:
            try:
                self.proc.wait(timeout=.15)  # Let the adapter close sessions on EOF.
            except subprocess.TimeoutExpired:
                self.proc.kill()  # Only our adapter subprocess; never a service PID.
                self.proc.wait(timeout=2)
        # The workers own their pipes. Do not block closing a pipe inherited by a child.
        self.reader.join(timeout=.05)
        self.writer.join(timeout=.05)


def safe_code(value: object, default: str | None = None) -> str | None:
    return value if isinstance(value, str) and value in CODES else default


def snapshots(response: dict) -> dict[str, dict]:
    out = {}
    for name, row in response["services"].items():
        try:
            phase, artifact, verified = row["phase"], row["artifact"], row["verified"]
            if phase not in {"STOPPED", "STARTING", "RUNNING", "CONFLICT", "FAILED", "UNKNOWN"} or artifact not in {
                "CURRENT", "STALE", "MISSING", "UNKNOWN", "NOT_REQUIRED"
            } or not token_list(verified) or not set(verified) <= CHECKS:
                raise ValueError
            if any(type(row[k]) is not bool for k in ("owned", "environmentMatch", "settled")):
                raise ValueError
            if phase in {"RUNNING", "STARTING"} and not token(row.get("instance")):
                raise ValueError
            if phase == "STOPPED" and (row.get("instance") is not None or row["owned"] or row["environmentMatch"]):
                raise ValueError
            clean = {k: row[k] for k in ("phase", "artifact", "verified", "owned", "environmentMatch", "settled")}
            if token(row.get("instance")):
                clean["instance"] = row["instance"]
            if token(row.get("runId")):
                clean["runId"] = row["runId"]
            if token(row.get("buildRunId")) and type(row.get("buildExitCode")) is int and -(2**31) <= row["buildExitCode"] < 2**32:
                clean["buildRunId"], clean["buildExitCode"] = row["buildRunId"], row["buildExitCode"]
            for k, high in (("pid", 2**32 - 1), ("port", 65535)):
                if type(row.get(k)) is int and 0 < row[k] <= high:
                    clean[k] = row[k]
            if (code := safe_code(row.get("code"))):
                clean["code"] = code
            out[name] = clean
        except (KeyError, TypeError, ValueError):
            raise AdapterError("ADAPTER_PROTOCOL") from None
    return out


@contextmanager
def project_lock(path: Path):
    with path.open("a+b") as file:
        file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Rejected("PROJECT_BUSY") from None
        yield  # Closing the descriptor releases the OS lock, including on caller termination.


def replace_json(path: Path, value: dict) -> None:
    tmp = trusted_path(path.parent, path.name + ".tmp")
    with tmp.open("wb") as file:
        file.write(encoded(value))
        file.flush()
        os.fsync(file.fileno())
    os.replace(tmp, path)


class Execution:
    def __init__(self, req, conf, deps, bdeps, adapter, save, t0):
        self.req, self.conf, self.deps, self.bdeps = req, conf, deps, bdeps
        self.adapter, self.save, self.t0 = adapter, save, t0
        self.rows: dict[str, dict] = {}
        self.views: dict[str, dict] = {}
        self.available = 0.0
        self.final = {n: {"name": n, "status": "PENDING"} for n in req["services"]}
        self.started: dict[str, float] = {}
        self.tickets: dict[str, str] = {}
        self.intents: dict[str, str] = {}
        self.preflight_ms: int | None = None
        self.global_error: str | None = None
        self.last_checkpoint: bytes | None = None

    def elapsed(self, t: float | None = None) -> int:
        return round(((time.monotonic() if t is None else t) - self.t0) * 1000)

    def observe(self, op, names, **fields) -> None:
        response = self.adapter.call(op, names, **fields)
        rows = snapshots(response)
        if not self.adapter.context["registrationRead"]:
            for row in rows.values():
                row["verified"] = [check for check in row["verified"] if check != "registration"]
        self.rows.update(rows)
        capacity = response.get("availableUnits")
        if not number(capacity, 0, 10**12):
            raise AdapterError("ADAPTER_RESOURCE_UNKNOWN")
        self.available = capacity
        if "code" in response:
            self.global_error = safe_code(response["code"], "ADAPTER_BLOCKED")
        for n in names:
            self.views[n] = self.rows[n]

    def set(self, name, status, code=None) -> None:
        row = self.views.get(name, {})
        old = self.final[name]
        self.final[name] = {"name": name, "status": status, **{k: row[k] for k in ("pid", "port", "verified") if k in row},
                            **{k: old[k] for k in ("dispatchMs", "buildExitCode") if k in old}}
        if status in {"READY", "RUNNING"}:
            if status == "READY":
                self.final[name]["readyMs"] = self.elapsed()
            if name in self.started:
                self.final[name]["startupMs"] = self.elapsed() - self.elapsed(self.started[name])
        if code:
            self.final[name]["code"] = code

    def ready(self, n: str, *, local_only: bool = False) -> bool:
        row = self.rows[n]
        checks = set(self.conf["services"][n]["checks"])
        if local_only:
            checks.discard("registration")
        return (row["phase"] == "RUNNING" and row["owned"] and row["environmentMatch"] and row["settled"]
                and (n not in self.tickets or self.tickets[n] == row.get("instance"))
                and (n not in self.intents or self.intents[n] != "start" or row.get("runId") == self.req["requestId"])
                and ("port" not in self.conf["services"][n]["checks"] or "port" in row)
                and checks <= set(row["verified"]))

    def registration_unverified(self, n: str) -> bool:
        return (not self.adapter.context["registrationRead"]
                and "registration" in self.conf["services"][n]["checks"] and self.ready(n, local_only=True))

    def hazard(self, n: str) -> str | None:
        row = self.rows[n]
        if row["phase"] == "CONFLICT":
            return safe_code(row.get("code"), "PORT_CONFLICT")
        if row["phase"] in {"RUNNING", "STARTING"}:
            if not row["owned"]:
                return "OWNERSHIP_MISMATCH"
            if not row["environmentMatch"]:
                return "ENVIRONMENT_CONFLICT"
        if row["phase"] == "UNKNOWN" or (row["phase"] == "STOPPED" and not row["settled"]):
            return "INSTANCE_UNKNOWN"
        return None

    def current_artifact(self, n) -> bool:
        return self.rows[n]["artifact"] in {"CURRENT", "NOT_REQUIRED"}

    def checkpoint(self) -> None:
        if self.req["action"] != "status":
            result = self.result()
            durable = encoded([{k: v for k, v in result.items() if k != "durationMs"}, self.intents, self.tickets])
            if durable != self.last_checkpoint:
                self.save(result, self.intents, self.tickets)
                self.last_checkpoint = durable

    def mutate(self, op, names, *, timeout=None) -> dict:
        for n in names:
            self.intents[n] = op
        self.checkpoint()  # Durable before sending any side effect.
        guard = {"prerequisites": {n: {d: self.rows[d]["instance"] for d in sorted(self.deps[n])} for n in names}} if op == "start" else {}
        reply = self.adapter.call(op, names, timeout=timeout,
                                  expected={n: self.rows[n].get("instance") for n in names}, **guard)
        if "code" in reply:
            raise AdapterError(safe_code(reply["code"], "ADAPTER_BLOCKED"))
        for row in reply["services"].values():
            if not isinstance(row, dict) or not isinstance(row.get("outcome"), str) or row["outcome"] not in {
                "ACCEPTED", "REJECTED", "BUILT", "FAILED"
            }:
                raise AdapterError("ADAPTER_PROTOCOL")
        return reply["services"]

    def stops(self, names: list[str]) -> None:
        remaining = set(names)
        while remaining:
            batch = [n for n in names if n in remaining and not any(n in self.deps[x] for x in remaining)]
            stop = []
            for n in batch:
                if any(n in self.deps[x] and self.final[x]["status"] != "STOPPED" for x in names if x not in remaining):
                    self.set(n, "BLOCKED", "DEPENDENT_NOT_STOPPED")
                elif self.rows[n]["phase"] == "STOPPED" and self.rows[n]["settled"]:
                    self.set(n, "STOPPED", self.rows[n].get("code"))
                elif self.rows[n]["phase"] in {"RUNNING", "STARTING"}:
                    stop.append(n)
                else:
                    self.set(n, "UNKNOWN", "STOP_NOT_PROVEN")
            if stop:
                reply = self.mutate("stop", stop)
                self.observe("observe", stop)
                if self.global_error:
                    raise AdapterError(self.global_error)
                for n in stop:
                    row = self.rows[n]
                    if reply[n]["outcome"] == "REJECTED":
                        self.set(n, "BLOCKED", safe_code(reply[n].get("code"), "STOP_REJECTED"))
                        self.intents.pop(n)
                    elif reply[n]["outcome"] == "ACCEPTED" and row["phase"] == "STOPPED" and row["settled"]:
                        self.set(n, "STOPPED")
                        self.intents.pop(n)
                    else:
                        self.set(n, "UNKNOWN", "STOP_NOT_PROVEN")
            remaining.difference_update(batch)
            self.checkpoint()

    def builds(self, names: list[str]) -> None:
        # Serialize builds to prevent concurrent clean/write conflicts.
        order = TopologicalSorter({n: self.bdeps[n] for n in names}).static_order()
        for n in order:
            if self.global_error:
                raise AdapterError(self.global_error)
            if any(self.final[d]["status"] != "BUILT" for d in self.bdeps[n]):
                self.set(n, "BLOCKED", "BUILD_DEPENDENCY_FAILED")
            elif self.final[n]["status"] == "PENDING":
                reply = self.mutate("build", [n], timeout=self.conf["services"][n].get("buildTimeoutSec", 900))[n]
                rc = reply.get("exitCode")
                if type(rc) is int and -(2**31) <= rc < 2**32:
                    self.final[n]["buildExitCode"] = rc
                if reply["outcome"] == "BUILT" and type(rc) is int and rc == 0:
                    self.observe("observe", [n])
                    row = self.rows[n]
                    if (not self.global_error and row["artifact"] == "CURRENT"
                            and row.get("buildRunId") == self.req["requestId"] and row.get("buildExitCode") == 0):
                        self.set(n, "BUILT")
                    else:
                        self.set(n, "FAILED", self.global_error or "BUILD_ARTIFACT_UNPROVEN")
                    self.intents.pop(n)
                elif reply["outcome"] == "REJECTED" or (reply["outcome"] == "FAILED" and type(rc) is int and rc != 0):
                    self.set(n, "FAILED", safe_code(reply.get("code"), "BUILD_FAILED"))
                    self.intents.pop(n)
                else:
                    self.set(n, "UNKNOWN", "BUILD_RESULT_UNPROVEN")
            self.checkpoint()

    def starts(self, names: list[str]) -> None:
        pending = set(names)
        waiting: set[str] = set()
        specs = self.conf["services"]
        # Topological order handles a ready prerequisite listed after its dependent.
        # Among runnable peers, prioritize the one that can unblock more selected targets.
        order = [n for n in TopologicalSorter(self.deps).static_order() if n in pending]
        deadlines = {}
        while pending or waiting:
            if self.global_error:
                raise AdapterError(self.global_error)
            now = time.monotonic()
            for n in list(waiting):
                row = self.rows[n]
                hazard = self.hazard(n)
                changed = n in self.tickets and row.get("instance") != self.tickets[n] and row["phase"] in {"RUNNING", "STARTING"}
                if hazard or changed or row["phase"] == "FAILED":
                    proven = row["phase"] == "FAILED" and row["settled"] and row.get("runId") == self.req["requestId"]
                    self.set(n, "UNKNOWN" if n in self.intents and not proven else "FAILED",
                             hazard or ("INSTANCE_CHANGED" if changed else safe_code(row.get("code"), "PROCESS_EXITED")))
                    if proven:
                        self.intents.pop(n, None)
                elif now <= deadlines[n] and self.ready(n):
                    self.set(n, "READY", safe_code(row.get("code")))
                    self.intents.pop(n, None)
                elif now <= deadlines[n] and self.registration_unverified(n):
                    self.set(n, "UNVERIFIED", "REGISTRY_READ_NOT_AUTHORIZED")
                    self.intents.pop(n, None)
                elif now >= deadlines[n]:
                    self.set(n, "TIMEOUT", safe_code(row.get("code"), "READINESS_TIMEOUT"))
                else:
                    continue
                waiting.remove(n)
            launch = []
            capacity = self.available
            # Re-evaluate failed dependency chains before selecting new work.
            changed = True
            while changed:
                changed = False
                for n in list(pending):
                    if any(self.final[d]["status"] not in {"PENDING", "STARTING", "READY"} for d in self.deps[n]):
                        self.set(n, "BLOCKED", "DEPENDENCY_NOT_READY")
                        pending.remove(n)
                        changed = True
            for n in order:
                if n in pending and all(self.final[d]["status"] == "READY" for d in self.deps[n]) and self.ready(n):
                    self.tickets[n] = self.rows[n]["instance"]
                    self.set(n, "READY", safe_code(self.rows[n].get("code")))
                    pending.remove(n)
            priority = sorted(names, key=lambda n: -sum(n in self.deps[x] for x in pending))
            for n in priority:
                if n not in pending or any(self.final[d]["status"] != "READY" for d in self.deps[n]):
                    continue
                row = self.rows[n]
                if (hazard := self.hazard(n)):
                    self.set(n, "BLOCKED", hazard)
                elif self.registration_unverified(n):
                    self.set(n, "UNVERIFIED", "REGISTRY_READ_NOT_AUTHORIZED")
                elif row["phase"] in {"RUNNING", "STARTING"}:
                    self.tickets[n] = row["instance"]
                    deadlines[n] = now + specs[n]["timeoutSec"]
                    waiting.add(n)
                    self.set(n, "STARTING")
                elif row["phase"] != "STOPPED" or not self.current_artifact(n):
                    self.set(n, "BLOCKED", "START_PRECONDITION")
                elif len(launch) + len(waiting) >= self.conf["resourceBudget"]["maxParallel"] or capacity < specs[n]["startupUnits"]:
                    continue
                else:
                    launch.append(n)
                    capacity -= specs[n]["startupUnits"]
                    self.started[n] = now
                    deadlines[n] = now + specs[n]["timeoutSec"]
                    self.final[n]["dispatchMs"] = self.elapsed(now)
                    self.set(n, "STARTING")
                pending.remove(n)
            if launch:
                reply = self.mutate("start", launch)
                for n in launch:
                    if reply[n]["outcome"] == "REJECTED":
                        self.set(n, "BLOCKED", safe_code(reply[n].get("code"), "START_REJECTED"))
                        self.intents.pop(n)
                    elif reply[n]["outcome"] == "ACCEPTED":
                        waiting.add(n)
                    else:
                        self.set(n, "UNKNOWN", "START_RESULT_UNPROVEN")
            self.checkpoint()
            if waiting:
                if not launch:
                    time.sleep(max(0, min(self.conf["probeIntervalSec"], min(deadlines[n] for n in waiting) - time.monotonic())))
                # Bound work per target in the adapter without dropping peers with later deadlines.
                probe_at = time.monotonic()
                remaining_ms = {n: max(0, int((deadlines[n] - probe_at) * 1000)) for n in sorted(waiting)}
                probe_names = [n for n in names if n in waiting or n in pending or self.final[n]["status"] == "READY"]
                self.observe("observe", probe_names, remainingMs=remaining_ms)
                for n in probe_names:
                    if self.final[n]["status"] == "READY" and not self.ready(n):
                        self.set(n, "FAILED", "READINESS_LOST")
                for n in waiting:
                    if n not in self.tickets and self.rows[n].get("runId") == self.req["requestId"] and self.rows[n].get("instance"):
                        self.tickets[n] = self.rows[n]["instance"]
            elif pending and not launch:
                for n in pending:
                    self.set(n, "BLOCKED", "INSUFFICIENT_RESOURCES" if all(
                        self.final[d]["status"] == "READY" for d in self.deps[n]) else "DEPENDENCY_NOT_READY")
                break

    def block_pending(self, names, code) -> None:
        for n in names:
            if self.final[n]["status"] == "PENDING":
                self.set(n, "BLOCKED", code)

    def execute(self) -> dict:
        names = self.req["services"]
        action = self.req["action"]
        try:
            self.observe("preflight", names)
            self.preflight_ms = self.elapsed()
            if self.global_error:
                for n in names:
                    self.set(n, "BLOCKED", self.global_error)
                return self.result()
            for n in names:
                if action != "build" and (hazard := self.hazard(n)):
                    self.set(n, "BLOCKED", hazard)
                elif action == "status":
                    phase = self.rows[n]["phase"]
                    self.set(n, "READY" if self.ready(n) else phase,
                             "REGISTRY_READ_NOT_AUTHORIZED" if self.registration_unverified(n) else self.rows[n].get("code"))
                elif action in {"start", "restart"} and not self.req["rebuild"] and not self.current_artifact(n) and (
                    action == "restart" or self.rows[n]["phase"] not in {"RUNNING", "STARTING"}
                ):
                    self.set(n, "BLOCKED", safe_code("ARTIFACT_" + self.rows[n]["artifact"], "ARTIFACT_UNKNOWN"))
                elif (action == "restart" and not self.adapter.context["registrationRead"]
                      and "registration" in self.conf["services"][n]["checks"]):
                    self.set(n, "BLOCKED", "REGISTRY_READ_NOT_AUTHORIZED")
                elif action == "restart" and (self.rows[n]["phase"] not in {"STARTING", "RUNNING", "STOPPED"}
                        or self.available < self.conf["services"][n]["startupUnits"]):
                    self.set(n, "BLOCKED", "RESTART_PRECONDITION")
            if action == "status":
                return self.result()
            if action in {"stop", "restart"}:
                if action == "restart" and any(self.final[n]["status"] != "PENDING" for n in names):
                    self.block_pending(names, "RESTART_PREFLIGHT_FAILED")
                    return self.result()  # Do not interrupt a healthy topology after failed global preflight.
                if action == "restart" and self.req["rebuild"]:
                    # The adapter preflights a *build-only* entry safe alongside live instances.
                    # Never take services down first to work around a locked artifact.
                    self.builds(names)
                    if any(self.final[n]["status"] != "BUILT" for n in names):
                        for n in names:
                            if self.final[n]["status"] in {"BUILT", "PENDING"}:
                                self.set(n, "BLOCKED", "RESTART_BUILD_PRECONDITION")
                        return self.result()
                    self.observe("preflight", names)
                    for n in names:
                        row = self.rows[n]
                        code = (self.global_error or self.hazard(n) or
                                ("RESTART_PRECONDITION" if row["phase"] not in {"STARTING", "RUNNING", "STOPPED"}
                                 or not self.current_artifact(n) or self.available < self.conf["services"][n]["startupUnits"] else None))
                        self.set(n, "BLOCKED" if code else "PENDING", code)
                    if any(self.final[n]["status"] != "PENDING" for n in names):
                        self.block_pending(names, "RESTART_PREFLIGHT_FAILED")
                        return self.result()
                for n in list(TopologicalSorter(self.deps).static_order())[::-1]:
                    if self.final[n]["status"] == "PENDING" and self.rows[n]["phase"] == "STOPPED":
                        self.set(n, "STOPPED", self.rows[n].get("code"))
                    elif any(self.final[x]["status"] == "BLOCKED" and n in self.deps[x] for x in names):
                        self.set(n, "BLOCKED", "DEPENDENT_NOT_STOPPED")
                self.stops([n for n in names if self.final[n]["status"] == "PENDING"])
                if action == "stop":
                    return self.result()
                for n in names:
                    if self.final[n]["status"] == "STOPPED":
                        self.set(n, "PENDING")
            if action == "build" or (action == "start" and self.req["rebuild"]):
                if action == "start":
                    for n in names:
                        if self.final[n]["status"] == "PENDING" and self.rows[n]["phase"] != "STOPPED":
                            self.set(n, "BLOCKED", "BUILD_REQUIRES_STOPPED_TARGET")
                self.builds(names)
                if action == "build":
                    return self.result()
                for n in names:
                    if self.final[n]["status"] == "BUILT":
                        self.set(n, "PENDING")
            if action in {"start", "restart"}:
                selected = [n for n in names if self.final[n]["status"] == "PENDING"]
                if selected:
                    if action == "restart" or self.req["rebuild"]:
                        self.observe("observe", selected)
                        for n in selected:
                            if self.rows[n]["phase"] != "STOPPED" or not self.rows[n]["settled"]:
                                self.set(n, "BLOCKED", "INSTANCE_CHANGED")
                        selected = [n for n in selected if self.final[n]["status"] == "PENDING"]
                    self.starts(selected)
        except AdapterError as error:
            self.global_error = str(error)
            for n in names:
                if self.final[n]["status"] in {"PENDING", "STARTING"} or n in self.intents:
                    self.set(n, "UNKNOWN" if n in self.intents else "BLOCKED", str(error))
        return self.result()

    def result(self) -> dict:
        action = self.req["action"]
        accepted = {"start": {"READY"}, "restart": {"READY"}, "stop": {"STOPPED"}, "build": {"BUILT"},
                    "status": {"READY", "RUNNING", "STARTING", "STOPPED", "FAILED"}}[action]
        return {"schemaVersion": 1, "runId": self.req["requestId"], "action": action,
                "environment": self.req["environment"], "success": not self.global_error and all(
                    row["status"] in accepted for row in self.final.values()), "durationMs": self.elapsed(),
                "preflightMs": self.preflight_ms, "services": list(self.final.values()),
                **({"error": self.global_error} if self.global_error else {}),
                **({"pendingRecovery": True} if self.intents else {})}


def with_project(workspace: Path, project: str, request: dict | None, run_id: str | None, t0: float,
                 no_registration_read: bool) -> dict:
    require(token(project) and (run_id is None or token(run_id)), "INVALID_PROJECT_OR_RUN_ID")
    runtime = trusted_path(workspace, f".agents/runtime/{project}")
    conf, contract = config_at(runtime)
    directory = trusted_path(runtime, ".service-runner")
    directory.mkdir(exist_ok=True)
    active_path = trusted_path(directory, "active.json")
    with project_lock(trusted_path(directory, "project.lock")):
        requested_id = run_id if run_id is not None else (request.get("requestId") if isinstance(request, dict) else None)
        require(token(requested_id), "INVALID_REQUEST_ID_OR_VERSION")
        journal = trusted_path(directory, f"run-{requested_id}.json")
        old = json_data(read_bytes(journal)) if journal.is_file() else None
        active = json_data(read_bytes(active_path)) if active_path.is_file() else {}
        active_id = active.get("runId")
        if run_id is not None:
            require(old is not None, "RUN_NOT_FOUND")
            require(old["contract"] == contract, "CONTRACT_CHANGED_RECOVERY_UNSAFE")
            request = old["request"]
        plan, deps, bdeps = plan_request(conf, request)
        if run_id is None and old is not None:
            require(old["request"] == plan and old["contract"] == contract, "REQUEST_ID_REUSED")
            old_result = old["result"]
            return {**old_result, "success": old_result["success"] and not old["intents"], "replay": True, "historical": True,
                    **({"error": "RECOVERY_REQUIRED"} if old["intents"] else {})}
        if run_id is None and plan["action"] != "status" and active_id:
            return {"success": False, "runId": active_id, "error": "RECOVERY_REQUIRED", "pendingRecovery": True}
        repo = Path(conf["worktrees"][plan["worktree"]]).resolve()
        require(repo.is_dir() and not workspace.is_relative_to(repo) and not runtime.is_relative_to(repo), "INVALID_REPO")
        require(Path(git(repo, "rev-parse", "--show-toplevel")).resolve() == repo
                and Path(git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
                == Path(conf["gitCommonDir"]).resolve(), "GIT_REPO_UNVERIFIED")
        argv = adapter_argv(runtime, conf)
        context = {"schemaVersion": 1, "runId": requested_id, "action": plan["action"], "environment": plan["environment"],
                   "repoDir": str(repo), "worktree": plan["worktree"], "rebuild": plan["rebuild"],
                   "registrationRead": plan["registrationRead"] and not no_registration_read and plan["action"] != "build"}
        adapter = Adapter(runtime, argv, context, conf["rpcTimeoutSec"])

        def save(result: dict, intents: dict, tickets: dict, *, done: bool = False) -> None:
            replace_json(journal, {"request": plan, "contract": contract, "intents": intents,
                                   "instances": tickets, "result": result})
            if done and not intents:
                replace_json(active_path, {})

        try:
            execution = Execution(plan, conf, deps, bdeps, adapter, save, t0)
            if run_id is not None:
                names = plan["services"]
                execution.observe("recover", names)
                unresolved = dict(old["intents"])
                execution.tickets.update(old.get("instances", {}))
                previous = {row["name"]: row for row in old["result"]["services"]}
                historical = active_id != run_id
                if execution.global_error:
                    raise AdapterError(execution.global_error)
                for n in names:
                    row, intent = execution.rows[n], unresolved.get(n)
                    same_run = row.get("runId") == run_id
                    if intent == "start" and same_run and execution.ready(n):
                        execution.tickets[n] = row["instance"]
                        execution.set(n, "READY")
                        unresolved.pop(n)
                    elif intent == "start" and same_run and row["settled"] and row["phase"] == "FAILED":
                        execution.set(n, "FAILED", row.get("code", "PROCESS_EXITED"))
                        unresolved.pop(n)
                    elif intent == "stop" and same_run and row["phase"] == "STOPPED" and row["settled"]:
                        execution.set(n, "STOPPED")
                        unresolved.pop(n)
                    elif intent == "build" and row.get("buildRunId") == run_id and "buildExitCode" in row:
                        rc = row["buildExitCode"]
                        execution.final[n]["buildExitCode"] = rc
                        if rc != 0 or row["artifact"] == "CURRENT":
                            execution.set(n, "BUILT" if rc == 0 else "FAILED", None if rc == 0 else "BUILD_FAILED")
                            unresolved.pop(n)
                        else:
                            execution.set(n, "UNKNOWN", "BUILD_ARTIFACT_UNPROVEN")
                    elif intent:
                        execution.set(n, "UNKNOWN", "RECOVERY_EVIDENCE_INCOMPLETE")
                    else:
                        previous_status = previous[n]["status"]
                        if previous_status == "READY":
                            execution.set(n, "READY" if execution.ready(n) else "UNKNOWN",
                                          None if execution.ready(n) else "LIVE_READINESS_UNPROVEN")
                        elif previous_status == "STOPPED":
                            stopped = row["phase"] == "STOPPED" and row["settled"]
                            execution.set(n, "STOPPED" if stopped else "UNKNOWN", None if stopped else "LIVE_STOP_UNPROVEN")
                        elif previous_status == "BUILT":
                            current = (row["artifact"] == "CURRENT" and row.get("buildRunId") == run_id
                                       and row.get("buildExitCode") == 0)
                            execution.set(n, "BUILT" if current else "UNKNOWN",
                                          None if current else "BUILD_ARTIFACT_UNPROVEN")
                            execution.final[n]["buildExitCode"] = previous[n]["buildExitCode"]
                        elif previous_status in {"PENDING", "STARTING"}:
                            execution.set(n, "UNKNOWN", "ACTION_NOT_CONFIRMED")
                        else:
                            execution.final[n] = previous[n].copy()
                        execution.final[n]["previousStatus"] = previous_status
                    execution.final[n]["livePhase"] = row["phase"]
                result = {**execution.result(), "recovered": True, "historical": historical, "pendingRecovery": bool(unresolved)}
                if unresolved:
                    result["success"] = False
                if not historical:
                    save(result, unresolved, execution.tickets, done=True)
                return result
            if plan["action"] == "status":
                return execution.execute()
            # Persist the request before marking the project active; no mutation occurs before both writes.
            execution.checkpoint()
            replace_json(active_path, {"runId": requested_id})
            result = execution.execute()
            save(result, execution.intents, execution.tickets, done=True)
            return result
        finally:
            adapter.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path, help="runtime workspace, not the service worktree")
    parser.add_argument("--project", required=True)
    parser.add_argument("--run-id", help="read-only service observation for a previous request; never resumes effects")
    parser.add_argument("--no-registration-read", action="store_true", help="narrow registration scope during recovery")
    args = parser.parse_args()
    t0 = time.monotonic()
    try:
        workspace = args.workspace.resolve(strict=True)
        require(workspace.is_dir(), "INVALID_WORKSPACE")
        require(not args.no_registration_read or args.run_id is not None, "INVALID_REGISTRATION_SCOPE")
        result = with_project(workspace, args.project, None if args.run_id is not None else json_data(sys.stdin.buffer.read(MAX_JSON + 1)),
                              args.run_id, t0, args.no_registration_read)
        rc = 0 if result["success"] else 1
    except Rejected as error:
        result, rc = {"error": str(error)}, 2
    except AdapterError as error:
        result, rc = {"error": str(error)}, 1
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, subprocess.SubprocessError):
        result, rc = {"error": "INPUT_OR_STATE_UNAVAILABLE"}, 2
    if "durationMs" in result and not result.get("replay"):
        result["durationMs"] = round((time.monotonic() - t0) * 1000)
    print(encoded({"schemaVersion": 1, "success": False, "services": [], **result}).decode("ascii"))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
