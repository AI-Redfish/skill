"""Given/When/Then tests with an isolated batch adapter. Run: python -B -m unittest discover -s tests."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

SKILL = Path(__file__).resolve().parents[1]
RUNNER = SKILL / "scripts/service_runner.py"
sys.path.insert(0, str(SKILL / "scripts"))


def read(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def adapter():
    from service_evidence import LogCursor, input_fingerprint

    runtime = Path.cwd()
    fixture = read(runtime / "fixture.json", {})
    state_file = runtime / "fixture-state.json"
    state = read(state_file, {})
    builds = read(runtime / "fixture-builds.json", {})
    log_cursors = {}
    initial_seen = set(state)
    pid = max((row["pid"] for row in state.values()), default=300)
    events = runtime / "events.jsonl"

    def event(**fields):
        with events.open("a", encoding="utf-8") as out:
            print(json.dumps({"t": time.monotonic(), **fields}), file=out)

    def snapshot(name, repo):
        spec = fixture.get("services", {}).get(name, {})
        if name not in initial_seen and spec.get("initial"):
            initial_seen.add(name)
            state[name] = {"started": time.monotonic(), "instance": "initial-" + name,
                           "pid": 200 + len(state), "environment": spec.get("environment", "isolated")}
        row = state.get(name)
        fresh = spec.get("artifact", "CURRENT")
        if "baseline" in spec:
            fresh = "CURRENT" if input_fingerprint(repo, spec["roots"]) == spec["baseline"] else "STALE"
        doc = {"phase": "STOPPED", "artifact": fresh, "owned": False, "environmentMatch": False,
               "verified": [], "settled": True, **builds.get(name, {})}
        if spec.get("conflict"):
            return {**doc, "phase": "CONFLICT", "code": "PORT_CONFLICT"}
        if spec.get("stalePid"):
            doc["code"] = "STALE_PID"
        if row is None:
            return doc
        age = time.monotonic() - row["started"]
        if spec.get("fail") and age >= spec.get("delay", .12):
            return {**doc, "phase": "FAILED", "code": "PROCESS_EXITED", "runId": row.get("runId")}
        doc.update(phase="RUNNING", owned=not spec.get("foreign", False), instance=row["instance"],
                   runId=row.get("runId"), pid=row["pid"], port=8000 + row["pid"], environmentMatch=(row["environment"] == environment),
                   verified=["process", "port"])
        if spec.get("initial") == "STARTING" or age < spec.get("delay", .12):
            doc["phase"] = "STARTING"
            doc["settled"] = False
            return doc
        if spec.get("log"):
            log = runtime / (name + ".log")
            if name not in log_cursors:
                log_cursors[name] = LogCursor(log)
            if not row.get("logged") and spec["log"] == "rotate":
                log.replace(log.with_suffix(".old"))
                log.write_text("BOOT_OK\n", encoding="utf-8")
                row["logged"] = True
            if log_cursors[name].matches(log, b"BOOT_OK", allow_rotation=spec["log"] == "rotate") or row.get("seen"):
                doc["verified"].append("startupLog")
                row["seen"] = True
        else:
            doc["verified"].append("startupLog")
        # Synthetic registry: correlate an instance generation before accepting health.
        registry = spec.get("registry", "healthy")
        if registry == "healthy":
            doc["verified"].append("registration")
        elif registry == "unavailable":
            doc["code"] = "REGISTRY_UNAVAILABLE"
        elif registry == "stale":
            doc["code"] = "REGISTRY_STALE"
        elif registry == "unhealthy":
            doc["code"] = "REGISTRY_UNHEALTHY"
        if not registration_read and "registration" in doc["verified"]:
            # Simulate a cached bit as well; runner must not accept it as fresh proof.
            doc["code"] = "REGISTRY_READ_NOT_AUTHORIZED"
        return doc

    for line in sys.stdin:
        msg = json.loads(line)
        environment = msg["environment"]
        op = msg["op"]
        registration_read = msg.get("registrationRead", True)
        repo = Path(msg["repoDir"])
        event(op=op, names=msg["services"], registrationRead=registration_read)
        if op in {"preflight", "observe", "recover"}:
            rows = {n: snapshot(n, repo) for n in msg["services"]}
            out = {"services": rows, "availableUnits": fixture.get("capacity", 8)}
            if op == "preflight" and fixture.get("environmentConflict"):
                out["code"] = "ENVIRONMENT_CONFLICT"
        else:
            rows = {}
            for n in msg["services"]:
                spec = fixture.get("services", {}).get(n, {})
                current = snapshot(n, repo)
                assert current.get("instance") == msg["expected"][n]
                event(op=op + "-service", names=[n])
                if op == "start":
                    assert n not in state
                    pid += 1
                    state[n] = {"pid": pid, "started": time.monotonic(),
                                "instance": msg["runId"] + "-" + n, "runId": msg["runId"], "environment": environment}
                    if spec.get("log"):
                        log = runtime / (n + ".log")
                        log.write_text("BOOT_OK\n", encoding="utf-8")  # historical line
                        log_cursors[n] = LogCursor(log)
                    rows[n] = {"outcome": "ACCEPTED"}
                elif op == "stop":
                    assert current["owned"] and current["environmentMatch"]
                    del state[n]
                    rows[n] = {"outcome": "ACCEPTED"}
                elif op == "build":
                    rows[n] = ({"outcome": "FAILED", "exitCode": 7} if spec.get("buildFail")
                               else {"outcome": "BUILT", "exitCode": 0})
                    if not spec.get("omitBuildReceipt"):
                        builds[n] = {"buildRunId": msg["runId"], "buildExitCode": rows[n]["exitCode"]}
                        write(runtime / "fixture-builds.json", builds)
                else:
                    raise AssertionError(op)
            out = {"services": rows}
        write(state_file, state)
        if op == "start" and fixture.get("hangAfterStart"):
            time.sleep(fixture.get("hangSec", 6))
            (runtime / "fixture-hang-finished").touch()
        print(json.dumps(out), flush=True)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="service 契约 ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, capture_output=True)
        self.workspace = self.root / "workspace"
        self.runtime = self.workspace / ".agents" / "runtime" / "demo"
        self.runtime.mkdir(parents=True)
        fixture_script = self.runtime / "fixture_adapter.py"
        fixture_script.write_bytes(Path(__file__).read_bytes())
        self.config = {
            "schemaVersion": 1, "worktrees": {"local": str(self.repo)},
            "gitCommonDir": str(self.repo / ".git"),
            "environments": ["isolated", "other"], "confirmedDefault": "isolated", "projectDefault": "other",
            "adapter": {"executable": sys.executable, "args": ["-B", "fixture_adapter.py", "--adapter"],
                        "files": {"fixture_adapter.py": hashlib.sha256(fixture_script.read_bytes()).hexdigest()}},
            "resourceBudget": {"maxParallel": 2}, "probeIntervalSec": .04, "rpcTimeoutSec": .5,
            "services": {n: {"checks": ["process", "port", "startupLog", "registration"], "timeoutSec": .45,
                             "startupUnits": 2, "dependsOn": deps}
                         for n, deps in {"a": [], "b": [], "c": ["a"], "d": ["c", "b"]}.items()},
        }
        self.env = {**os.environ, "PYTHONPATH": str(SKILL / "scripts"), "PYTHONUTF8": "1"}
        self.base = [sys.executable, "-B", str(RUNNER), "--workspace", str(self.workspace), "--project", "demo"]
        self.serial = 0

    def setup_inputs(self, fixture):
        write(self.runtime / "service-runtime.json", self.config)
        write(self.runtime / "fixture.json", fixture)

    def request(self, names, action="start", **fields):
        self.serial += 1
        return {"schemaVersion": 1, "requestId": "test-" + str(self.serial), "action": action,
                "worktree": "local", "services": names, **fields}

    def call(self, request=None, run_id=None, no_registration_read=False):
        argv = self.base + (["--run-id", run_id] if run_id is not None else [])
        if no_registration_read:
            argv.append("--no-registration-read")
        proc = subprocess.run(argv, input="" if request is None else json.dumps(request), text=True,
                              encoding="utf-8", capture_output=True, timeout=12, env=self.env)
        self.assertTrue(proc.stdout, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(proc.returncode == 0, data["success"], data)
        return data

    def events(self, op):
        path = self.runtime / "events.jsonl"
        return [x for line in path.read_text(encoding="utf-8").splitlines()
                if (x := json.loads(line))["op"] == op] if path.exists() else []

    @staticmethod
    def states(data):
        return {s["name"]: s["status"] for s in data["services"]}

    def test_parallel_multilevel_and_rolling(self):
        # Given A and B overlap, C depends only on A and D depends on B/C.
        self.config["services"]["b"]["timeoutSec"] = 1.1
        self.setup_inputs({"services": {"b": {"delay": .47}}})
        result = self.call(self.request(["a", "b", "c", "d"]))
        self.assertEqual(self.states(result), dict.fromkeys("abcd", "READY"), result)
        self.assertEqual([x["names"] for x in self.events("start")], [["a", "b"], ["c"], ["d"]])
        a, b, c, d = result["services"]
        self.assertLessEqual(c["dispatchMs"] - a["readyMs"], 300)
        self.assertLess(c["dispatchMs"], b["readyMs"])
        self.assertGreaterEqual(d["dispatchMs"], max(c["readyMs"], b["readyMs"]))
        self.assertLess(result["durationMs"] - d["readyMs"], 350)

    def test_repeat_running_and_replaying_id_never_launch_twice(self):
        self.setup_inputs({})
        req = self.request(["a"])
        self.assertEqual(self.states(self.call(req)), {"a": "READY"})
        self.assertEqual(self.states(self.call(req)), {"a": "READY"})
        self.assertEqual(self.states(self.call(self.request(["a"]))), {"a": "READY"})
        self.assertEqual(len(self.events("start-service")), 1)
        self.assertEqual(len(self.events("preflight")), 2)

    def test_starting_is_observed_and_timeout_does_not_launch_again(self):
        self.setup_inputs({"services": {"a": {"initial": "STARTING"}}})
        result = self.call(self.request(["a"]))
        self.assertEqual(self.states(result), {"a": "TIMEOUT"})
        self.assertEqual(self.events("start"), [])

    def test_stale_pid_is_not_ownership_and_foreign_port_is_not_stopped(self):
        self.setup_inputs({"services": {"a": {"stalePid": True}, "b": {"conflict": True},
                                         "c": {"initial": "RUNNING", "foreign": True}}})
        result = self.call(self.request(["a", "b", "c"], "stop"))
        self.assertEqual(self.states(result), {"a": "STOPPED", "b": "BLOCKED", "c": "BLOCKED"})
        self.assertEqual(self.events("stop"), [])

    def test_failure_blocks_descendants_only(self):
        self.setup_inputs({"services": {"a": {"fail": True}}})
        result = self.call(self.request(["a", "b", "c", "d"]))
        self.assertEqual(self.states(result), {"a": "FAILED", "b": "READY", "c": "BLOCKED", "d": "BLOCKED"})
        self.assertEqual([x["names"] for x in self.events("start")], [["a", "b"]])

    def test_conflict_before_restart_and_runtime_override_without_build(self):
        self.setup_inputs({"environmentConflict": True, "services": {"a": {"initial": "RUNNING"}}})
        self.assertFalse(self.call(self.request(["a"], "restart", environment="other"))["success"])
        self.assertEqual(self.events("stop"), [])
        (self.runtime / "fixture-state.json").unlink()
        self.setup_inputs({})
        result = self.call(self.request(["a"], environment="other"))
        self.assertTrue(result["success"], result)
        self.assertEqual(read(self.runtime / "fixture-state.json", {})["a"]["environment"], "other")
        self.assertEqual(self.events("build"), [])

    def test_registry_and_new_log_evidence(self):
        for registry, status, reason in [("unavailable", "TIMEOUT", "REGISTRY_UNAVAILABLE"),
                                         ("unhealthy", "TIMEOUT", "REGISTRY_UNHEALTHY"),
                                         ("stale", "TIMEOUT", "REGISTRY_STALE"),
                                         ("healthy", "TIMEOUT", "READINESS_TIMEOUT"),
                                         ("healthy", "READY", None)]:
            with self.subTest(registry=registry, status=status):
                # Each fixture is a separate simulated runtime; never discard a real recovery record.
                (self.runtime / "fixture-state.json").unlink(missing_ok=True)
                (self.runtime / ".service-runner" / "active.json").unlink(missing_ok=True)
                spec = {"registry": registry, "log": "historical" if reason == "READINESS_TIMEOUT" else "rotate"}
                self.setup_inputs({"services": {"a": spec}})
                result = self.call(self.request(["a"]))
                self.assertEqual(self.states(result), {"a": status}, result)
                if reason:
                    self.assertEqual(result["services"][0]["code"], reason)

    def test_artifact_new_deleted_and_dirty_inputs_without_build_authorization(self):
        from service_evidence import input_fingerprint

        src = self.repo / "src"
        src.mkdir()
        (src / "entry").write_bytes(b"old")
        (self.repo / "build.cfg").write_bytes(b"v1")
        roots = ["src", "build.cfg"]
        baseline = input_fingerprint(self.repo, roots)
        self.setup_inputs({"services": {"a": {"roots": roots, "baseline": baseline}}})
        self.assertTrue(self.call(self.request(["a"]))["success"])
        for file, contents in [(src / "new", b"new"), (src / "entry", None), (self.repo / "build.cfg", b"v2")]:
            with self.subTest(file=file.name):
                before = file.read_bytes() if file.exists() else None
                if contents is None:
                    file.unlink()
                else:
                    file.write_bytes(contents)
                (self.runtime / "fixture-state.json").unlink(missing_ok=True)
                outcome = self.call(self.request(["a"]))
                self.assertEqual(self.states(outcome), {"a": "BLOCKED"}, outcome)
                if before is None:
                    file.unlink()
                else:
                    file.write_bytes(before)
        self.assertEqual(len(self.events("start-service")), 1)
        self.assertFalse(self.events("build"))

    def test_unknown_start_rpc_recovers_read_only(self):
        self.setup_inputs({"hangAfterStart": True})
        req = self.request(["a"])
        result = self.call(req)
        self.assertEqual(self.states(result), {"a": "UNKNOWN"}, result)
        self.assertFalse(self.call(self.request(["a"]))["success"])
        recovered = self.call(run_id=req["requestId"])
        self.assertEqual(self.states(recovered), {"a": "READY"}, recovered)
        self.assertEqual(len(self.events("start-service")), 1)
        self.assertEqual(len(self.events("recover")), 1)

    def test_build_isolated_and_restart_stops_in_reverse_order(self):
        self.setup_inputs({})
        self.assertEqual(self.states(self.call(self.request(["a"], "build"))), {"a": "BUILT"})
        self.assertEqual(self.events("start"), [])
        self.assertTrue(self.call(self.request(["a", "c"]))["success"])
        self.assertTrue(self.call(self.request(["a", "c"], "restart"))["success"])
        self.assertEqual([x["names"] for x in self.events("stop")], [["c"], ["a"]])

    def test_invalid_contract_and_budget_fail_before_mutation(self):
        self.setup_inputs({"capacity": 1})
        self.assertFalse(self.call(self.request(["a"]))["success"])
        self.assertFalse(self.call(self.request(["a"], command=["bogus"]))["success"])
        self.assertFalse(self.call(self.request(["a"], "status", rebuild=True))["success"])
        self.assertFalse(self.call(self.request(["a"], dependsOn={"a": ["a"]}))["success"])
        self.assertFalse(self.events("start"))

    def test_ready_dependency_releases_target_in_reverse_input_order(self):
        self.setup_inputs({"services": {"a": {"initial": "RUNNING", "delay": 0}}})
        self.assertEqual(self.states(self.call(self.request(["c", "a"]))), {"c": "READY", "a": "READY"})
        self.assertEqual([x["names"] for x in self.events("start")], [["c"]])

    def test_start_and_build_does_not_stop_or_rebuild_live_instance(self):
        self.setup_inputs({"services": {"a": {"initial": "RUNNING"}}})
        self.assertEqual(self.states(self.call(self.request(["a"], rebuild=True))), {"a": "BLOCKED"})
        for op in ("stop", "build", "start"):
            self.assertFalse(self.events(op))

    def test_restart_build_failure_never_stops_existing_targets(self):
        self.setup_inputs({"services": {"a": {"initial": "RUNNING", "buildFail": True}}})
        outcome = self.call(self.request(["a"], "restart", rebuild=True))
        self.assertEqual(self.states(outcome), {"a": "FAILED"}, outcome)
        self.assertEqual(outcome["services"][0]["buildExitCode"], 7)
        self.assertFalse(self.events("stop"))
        self.assertFalse(self.events("start"))

    def test_exit_zero_and_old_artifact_are_not_a_fresh_build(self):
        self.setup_inputs({"services": {"a": {"initial": "RUNNING", "omitBuildReceipt": True}}})
        outcome = self.call(self.request(["a"], "restart", rebuild=True))
        self.assertEqual(self.states(outcome), {"a": "FAILED"}, outcome)
        self.assertEqual(outcome["services"][0]["code"], "BUILD_ARTIFACT_UNPROVEN")
        self.assertFalse(self.events("stop"))

    def test_stale_artifact_in_one_restart_target_blocks_all_stops(self):
        self.setup_inputs({"services": {"a": {"initial": "RUNNING"},
                                         "b": {"initial": "RUNNING", "artifact": "STALE"}}})
        outcome = self.call(self.request(["a", "b"], "restart"))
        self.assertEqual(self.states(outcome), {"a": "BLOCKED", "b": "BLOCKED"}, outcome)
        self.assertFalse(self.events("stop"))
        self.assertFalse(self.events("build"))

    def test_host_timeout_does_not_require_adapter_response_to_record_start(self):
        self.config["rpcTimeoutSec"] = 2
        self.setup_inputs({"hangAfterStart": True, "hangSec": 1.1})
        self.addCleanup(self.wait_for_fixture_exit)
        req = self.request(["a"])
        with subprocess.Popen(self.base, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              env=self.env) as parent:
            try:
                parent.stdin.write(json.dumps(req).encode())
                parent.stdin.close()
                deadline = time.monotonic() + 4
                while not any(row.get("runId") == req["requestId"] for row in
                              read(self.runtime / "fixture-state.json", {}).values()):
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.02)
                parent.kill()
                parent.wait(timeout=2)
            finally:
                if parent.poll() is None:
                    parent.kill()
        self.assertFalse(self.call(self.request(["a"]))["success"])
        time.sleep(.14)
        self.assertEqual(self.states(self.call(run_id=req["requestId"])), {"a": "READY"})
        self.assertEqual(len(self.events("start-service")), 1)

    def wait_for_fixture_exit(self):
        # A host kill leaves the adapter briefly alive on Windows; wait before deleting its cwd.
        finished = self.runtime / "fixture-hang-finished"
        deadline = time.monotonic() + 3
        while not finished.exists() and time.monotonic() < deadline:
            time.sleep(.04)
        time.sleep(.1)

    def test_denied_registration_query_never_releases_downstream(self):
        self.setup_inputs({})
        result = self.call(self.request(["a", "c"], registrationRead=False))
        self.assertEqual(self.states(result), {"a": "UNVERIFIED", "c": "BLOCKED"}, result)
        self.assertEqual(result["services"][0]["code"], "REGISTRY_READ_NOT_AUTHORIZED")
        self.assertNotIn("registration", result["services"][0]["verified"])
        self.assertEqual([x["names"] for x in self.events("start-service")], [["a"]])
        self.assertTrue(all(not x["registrationRead"] for x in self.events("observe")))

    def test_restart_preserves_running_group_when_required_registration_query_is_denied(self):
        self.setup_inputs({"services": {"a": {"initial": "RUNNING"}, "c": {"initial": "RUNNING"}}})
        result = self.call(self.request(["a", "c"], "restart", registrationRead=False))
        self.assertEqual(self.states(result), {"a": "BLOCKED", "c": "BLOCKED"}, result)
        self.assertFalse(self.events("stop"))
        self.assertFalse(self.events("start"))

    def test_recovery_can_narrow_but_not_expand_registration_scope(self):
        self.setup_inputs({})
        req = self.request(["a"])
        self.assertTrue(self.call(req)["success"])
        result = self.call(run_id=req["requestId"], no_registration_read=True)
        self.assertNotEqual(self.states(result), {"a": "READY"}, result)
        self.assertFalse(self.events("recover")[0]["registrationRead"])
        self.assertEqual(len(self.events("start-service")), 1)

    def test_historical_ready_never_claims_replacement_instance(self):
        self.setup_inputs({})
        first = self.request(["a"])
        self.assertTrue(self.call(first)["success"])
        self.assertTrue(self.call(self.request(["a"], "restart"))["success"])
        result = self.call(run_id=first["requestId"])
        self.assertEqual(self.states(result), {"a": "UNKNOWN"}, result)
        self.assertEqual(result["services"][0]["livePhase"], "RUNNING")

    def test_recovery_does_not_claim_historical_build_is_still_current(self):
        self.setup_inputs({})
        req = self.request(["a"], "build")
        self.assertTrue(self.call(req)["success"])
        self.setup_inputs({"services": {"a": {"artifact": "STALE"}}})
        self.assertEqual(self.states(self.call(run_id=req["requestId"])), {"a": "UNKNOWN"})

    def test_content_fingerprint_sees_same_size_and_time_changes(self):
        from service_evidence import input_fingerprint

        p = self.repo / "root.txt"
        p.write_bytes(b"aaa")
        t = p.stat()
        old = input_fingerprint(self.repo, ["root.txt"])
        p.write_bytes(b"bbb")
        os.utime(p, ns=(t.st_atime_ns, t.st_mtime_ns))
        self.assertNotEqual(old, input_fingerprint(self.repo, ["root.txt"]))


if __name__ == "__main__":
    if sys.argv[1:] == ["--adapter"]:
        adapter()
    else:
        unittest.main()
