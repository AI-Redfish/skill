#!/usr/bin/env python3
"""Run trigger evaluation for a skill description using the configured Pi CLI.

Each query runs in an isolated temporary project with the skill discoverable at
``.agents/skills/<name>``; Pi only loads project-local skills for a project it
trusts, so ``--approve`` is passed automatically. A trigger is recorded only
when Pi actually reads that ``SKILL.md`` — the ``read`` tool call in the JSON
event stream — never from what the answer claims.

The description under test is what the model sees: when a skill directory is
given it is copied as is and its frontmatter ``description`` is replaced with
the one being evaluated (``--description``, or each iteration's proposal when
``run_loop.py`` drives the loop).

Runs that time out or fail are not silent "non-triggers": they are reported on
stderr as they happen, excluded from the trigger rate, and counted in the
``errors`` field of each result. A query with no completed run cannot pass.
Claude CLI is not used; the process plumbing lives in ``scripts.pi_cli``.
"""

import argparse
import json
import os
import shutil
import sys
import tempfile
from concurrent.futures import Executor, ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from dataclasses import asdict, dataclass
from pathlib import Path

from scripts import pi_cli
from scripts.utils import configure_stdio, dated_out_dir, parse_frontmatter, parse_skill_md, replace_frontmatter_description

#: Pi only loads project-local skills for a project it trusts (``--approve``).
EVAL_FLAGS = ("--approve",)

#: Commands the agent under test must not run. It keeps the normal tool set, but
#: a meta-skill (skill-creator, skill-creator-plus) that is asked to "verify the
#: trigger rate" or "produce a test report" follows its own instructions and
#: launches real evaluations, clones and installs inside the throwaway project:
#: nested process pools, network traffic, stray processes that outlive the run
#: and eat the shared model quota. Stand-ins that fail fast are put first on PATH.
SANDBOX_BLOCKED_COMMANDS = ("python", "python3", "py", "pip", "pip3", "uv", "git", "npx", "npm")
SANDBOX_NOTICE = "[trigger-evaluation sandbox] '{name}' is not available in this throwaway project; answer in text instead."
#: Sandboxes live under this directory when the variable is set (else the system
#: temp dir). A dedicated root keeps them apart from other sessions' temp files,
#: so cleanups can be scoped to it and never hit a run that is still in flight.
SANDBOX_ROOT_ENV = "SKILL_EVAL_SANDBOX_ROOT"


def find_project_root() -> Path:
    """Return the Git root, without probing/creating a host-specific directory."""
    import subprocess

    current = Path.cwd()
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=current,
        capture_output=True, check=False,
    )
    if result.returncode == 0 and result.stdout.strip():
        return Path(result.stdout.decode("utf-8", errors="replace").strip())
    return current


@dataclass
class QueryOutcome:
    """Result of running one query once."""

    triggered: bool
    #: Set when the run did not complete cleanly (timeout, lost pipe, model error).
    error: str | None = None
    elapsed: float = 0.0
    #: True when the agent worked on the task until the timeout without ever
    #: opening the skill — still a valid "did not trigger" sample.
    worked_until_timeout: bool = False


def _normalized(path: Path) -> str:
    try:
        return os.path.normcase(str(path.resolve()))
    except (OSError, ValueError):
        return os.path.normcase(str(path))


def skill_read_detected(events, skill_file, workdir) -> bool:
    """True when an event shows a ``read`` of ``skill_file`` (absolute, or relative to ``workdir``)."""
    target = _normalized(Path(skill_file))
    for event in events:
        if not isinstance(event, dict) or event.get("type") != "tool_execution_start":
            continue
        if event.get("toolName") not in ("read", "Read"):
            continue
        args = event.get("args")
        raw_path = args.get("path") or args.get("file_path") if isinstance(args, dict) else None
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = Path(workdir) / candidate
        if _normalized(candidate) == target:
            return True
    return False


def stage_skill(skill_dir: Path, skill_name: str, description: str, skill_source=None) -> None:
    """Materialise the skill under test at ``skill_dir`` with ``description`` in its frontmatter.

    With a ``skill_source`` (SKILL.md or its directory) the whole skill is
    copied so references and scripts are available; without one, a stub
    SKILL.md is written from the description alone.
    """
    skill_dir.mkdir(parents=True)
    source = Path(skill_source) if skill_source else None
    if source is None:
        indented_desc = "\n  ".join(description.split("\n"))
        (skill_dir / "SKILL.md").write_bytes(
            f"---\nname: {skill_name}\ndescription: |\n  {indented_desc}\n---\n".encode("utf-8")
        )
        return
    source_dir = source if source.is_dir() else source.parent
    shutil.copytree(
        source_dir, skill_dir, dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"),
    )
    skill_file = skill_dir / "SKILL.md"
    # Bytes in, bytes out: text mode would translate LF files to CRLF on Windows.
    raw = skill_file.read_bytes()
    _, current = parse_frontmatter(raw.decode("utf-8-sig"))
    if current != description:
        skill_file.write_bytes(replace_frontmatter_description(raw.decode("utf-8-sig"), description).encode("utf-8"))


def stage_sandbox_bin(directory: Path) -> Path:
    """Create fail-fast stand-ins for :data:`SANDBOX_BLOCKED_COMMANDS` and return the directory.

    Windows gets both a ``.cmd`` (cmd.exe / PowerShell) and an extensionless sh
    script (Git Bash, which does not resolve ``foo`` to ``foo.cmd``).
    """
    directory.mkdir(parents=True, exist_ok=True)
    for name in SANDBOX_BLOCKED_COMMANDS:
        notice = SANDBOX_NOTICE.format(name=name)
        if os.name == "nt":
            (directory / f"{name}.cmd").write_bytes(
                ("@echo off\r\necho " + notice + " 1>&2\r\nexit /b 1\r\n").encode("utf-8")
            )
        script = directory / name
        script.write_text(f"#!/bin/sh\necho \"{notice}\" >&2\nexit 1\n", encoding="utf-8")
        if os.name != "nt":
            script.chmod(0o755)
    return directory


def _sandbox_root(workdir: Path | None = None) -> str:
    """Sandbox root (rule 10): ``SKILL_EVAL_SANDBOX_ROOT`` wins, else
    ``<workdir>/.agents/out/YYYYMMDD/skill-creator-plus/eval-sandboxes``.

    Never falls back to the system TEMP: an unusable location is a ``RuntimeError``.
    """
    root = os.environ.get(SANDBOX_ROOT_ENV, "").strip()
    try:
        if root:
            Path(root).mkdir(parents=True, exist_ok=True)
            return root
        return str(dated_out_dir(Path(workdir) if workdir else Path.cwd(), "skill-creator-plus", "eval-sandboxes"))
    except OSError as exc:
        raise RuntimeError(
            f"Cannot create the eval sandbox root ({exc}); set {SANDBOX_ROOT_ENV} or --workdir to a writable workspace"
        ) from exc


def run_single_query(
    query: str,
    skill_name: str,
    skill_description: str,
    timeout: int,
    project_root: str,
    model: str | None = None,
    skill_source=None,
    sandbox_root: str | None = None,
) -> QueryOutcome:
    """Run a query against the staged skill in a disposable project and detect a real skill read."""
    workdir = Path(tempfile.mkdtemp(prefix="skill-creator-eval-", dir=sandbox_root or _sandbox_root()))
    sandbox_bin = workdir.parent / (workdir.name + ".bin")
    try:
        skill_dir = workdir / ".agents" / "skills" / skill_name
        stage_skill(skill_dir, skill_name, skill_description, skill_source)
        stage_sandbox_bin(sandbox_bin)
        result = pi_cli.run_pi(prompt=query, cwd=workdir, model=model, flags=EVAL_FLAGS, timeout=timeout,
                               path_prefix=sandbox_bin)
        triggered = skill_read_detected(result.events, skill_dir / "SKILL.md", workdir)
        return QueryOutcome(triggered=triggered, error=_run_error(result, triggered), elapsed=result.elapsed,
                            worked_until_timeout=result.timed_out and not triggered and _agent_worked(result.events))
    except Exception as exc:  # noqa: BLE001 - a failed run must still become a data point
        return QueryOutcome(triggered=False, error=f"{type(exc).__name__}: {exc}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        shutil.rmtree(sandbox_bin, ignore_errors=True)


def _agent_worked(events) -> bool:
    """True when the stream shows the agent got going (a tool call, or a finished answer)."""
    for message in pi_cli.assistant_messages(events):
        stop = message.get("stopReason")
        if stop == "toolUse":
            return True
        if stop in ("stop", "length") and pi_cli.message_text(message).strip():
            return True
    return False


def _run_error(result: pi_cli.PiResult, triggered: bool) -> str | None:
    """Describe why a run did not complete cleanly, or ``None`` when it did."""
    if result.timed_out:
        # An agent that spent the whole budget building something without once
        # opening the skill is a valid "did not trigger"; only a run that never
        # got going is inconclusive.
        if triggered or _agent_worked(result.events):
            return None
        return "timed out"
    if result.output_lost:
        return "stdout pipe lost: " + ("; ".join(result.read_errors) or "unknown reason")
    if not result.events:
        detail = result.stderr.strip()[-300:] or "no stderr"
        return f"no events (exit code {result.returncode}); stderr: {detail}"
    details = pi_cli.error_details(result.events)
    if details and not triggered:
        return "; ".join(details)
    return None


#: A worker process can be killed by something outside our control (another
#: session cleaning up processes, an OS hiccup). Unfinished runs are then
#: resubmitted on a fresh pool this many times before they count as incomplete.
POOL_RESTART_ATTEMPTS = 3


def _write_checkpoint(checkpoint: Path | None, outcomes: dict[str, list[QueryOutcome]]) -> None:
    """Atomically record every finished run so an interrupted eval can resume."""
    if checkpoint is None:
        return
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    tmp = checkpoint.with_suffix(checkpoint.suffix + ".tmp")
    tmp.write_text(json.dumps({q: [asdict(o) for o in runs] for q, runs in outcomes.items()}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, checkpoint)


def _load_checkpoint(checkpoint: Path) -> dict[str, list[QueryOutcome]]:
    saved = json.loads(checkpoint.read_text(encoding="utf-8"))
    return {q: [QueryOutcome(**run) for run in runs] for q, runs in saved.items()}


def run_eval(
    eval_set: list[dict],
    skill_name: str,
    description: str,
    num_workers: int,
    timeout: int,
    project_root: Path,
    runs_per_query: int = 1,
    trigger_threshold: float = 0.5,
    model: str | None = None,
    skill_source=None,
    worker=None,
    checkpoint: Path | None = None,
    resume: bool = False,
    sandbox_root: str | None = None,
) -> dict:
    """Run the full eval set and return results.

    ``worker`` replaces :func:`run_single_query` (tests inject a fake); it then
    runs on threads because it does not need to be picklable. If a process pool
    breaks (a worker died abruptly), the runs that did not finish are
    resubmitted on a fresh pool up to :data:`POOL_RESTART_ATTEMPTS` times.
    With ``checkpoint`` every finished run is saved; with ``resume`` the runs
    already in that file count towards ``runs_per_query`` and are not repeated.
    """
    outcomes: dict[str, list[QueryOutcome]] = {item["query"]: [] for item in eval_set}
    if resume and checkpoint is not None and checkpoint.is_file():
        for query, runs in _load_checkpoint(checkpoint).items():
            if query in outcomes:
                outcomes[query] = runs
        restored = sum(len(runs) for runs in outcomes.values())
        print(f"Resuming: {restored} finished run(s) loaded from {checkpoint}", file=sys.stderr)
    elif resume:
        print("Resuming: no checkpoint yet, starting fresh", file=sys.stderr)
    call = worker or run_single_query

    def missing(query: str) -> int:
        return max(0, runs_per_query - len(outcomes[query]))

    remaining = [item["query"] for item in eval_set for _ in range(missing(item["query"]))]

    for attempt in range(1, POOL_RESTART_ATTEMPTS + 1):
        if not remaining:
            break
        interrupted: list[str] = []
        executor: Executor = (
            ProcessPoolExecutor(max_workers=max(1, num_workers)) if worker is None
            else ThreadPoolExecutor(max_workers=max(1, num_workers))
        )
        with executor as pool:
            future_to_query = {}
            # A test-injected worker keeps its positional contract; only the real worker learns the sandbox root.
            extra = {} if worker is not None else {"sandbox_root": sandbox_root}
            for query in remaining:
                future = pool.submit(
                    call, query, skill_name, description, timeout, str(project_root), model, skill_source, **extra,
                )
                future_to_query[future] = query
            for future in as_completed(future_to_query):
                query = future_to_query[future]
                try:
                    outcome = future.result()
                except BrokenProcessPool:
                    interrupted.append(query)
                    continue
                except Exception as exc:  # noqa: BLE001 - keep the other runs
                    outcome = QueryOutcome(triggered=False, error=f"worker crashed: {type(exc).__name__}: {exc}")
                if outcome.error and not outcome.triggered:
                    print(f"Warning: run did not complete for {query[:60]!r}: {outcome.error}", file=sys.stderr)
                outcomes[query].append(outcome)
                _write_checkpoint(checkpoint, outcomes)
        if interrupted:
            print(
                f"Warning: a worker process died abruptly ({len(interrupted)} run(s) unfinished); "
                f"resubmitting on a fresh pool (attempt {attempt}/{POOL_RESTART_ATTEMPTS})",
                file=sys.stderr,
            )
        remaining = interrupted

    for query in remaining:  # gave up after the last attempt
        outcomes[query].append(QueryOutcome(triggered=False, error="worker process died repeatedly (BrokenProcessPool)"))

    results = []
    for item in eval_set:
        runs = outcomes[item["query"]]
        counted = [run for run in runs if not run.error]
        triggers = sum(run.triggered for run in counted)
        trigger_rate = triggers / len(counted) if counted else 0.0
        should_trigger = item["should_trigger"]
        did_pass = bool(counted) and (
            trigger_rate >= trigger_threshold if should_trigger else trigger_rate < trigger_threshold
        )
        reasons: list[str] = []
        for run in runs:
            if run.error and run.error not in reasons:
                reasons.append(run.error)
        results.append({
            "query": item["query"],
            "should_trigger": should_trigger,
            "trigger_rate": trigger_rate,
            "triggers": triggers,
            "runs": len(counted),
            "errors": len(runs) - len(counted),
            "error_details": reasons[:3],
            #: counted runs in which the agent worked until the timeout without reading the skill
            "timed_out_untriggered": sum(1 for run in counted if run.worked_until_timeout),
            "pass": did_pass,
            "elapsed_seconds": round(sum(run.elapsed for run in runs), 1),
        })

    passed = sum(1 for r in results if r["pass"])
    total = len(results)

    return {
        "skill_name": skill_name,
        "description": description,
        "results": results,
        "summary": {
            "total": total,
            "passed": passed,
            "failed": total - passed,
            "errors": sum(r["errors"] for r in results),
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Run trigger evaluation for a skill description")
    parser.add_argument("--eval-set", required=True, help="Path to eval set JSON file")
    parser.add_argument("--skill-path", required=True, help="Path to skill directory")
    parser.add_argument("--description", default=None, help="Override description to test (replaces the frontmatter of the staged skill)")
    parser.add_argument("--num-workers", type=int, default=4, help="Parallel runs; lower it on rate-limited plans")
    parser.add_argument("--timeout", type=int, default=180, help="Timeout per run in seconds")
    parser.add_argument("--runs-per-query", type=int, default=3, help="Number of runs per query")
    parser.add_argument("--trigger-threshold", type=float, default=0.5, help="Trigger rate threshold")
    parser.add_argument("--model", default=None, help="Model for Pi (provider/id); default: Pi's configured model")
    parser.add_argument("--checkpoint", default=None,
                        help="Save every finished run to this JSON file (lets an interrupted eval resume)")
    parser.add_argument("--resume", action="store_true",
                        help="with --checkpoint: count the runs already saved towards --runs-per-query and run only the rest")
    parser.add_argument("--verbose", action="store_true", help="Print progress to stderr")
    parser.add_argument("--workdir", default=".", help="Runtime workspace whose .agents/out/YYYYMMDD/ holds the eval sandboxes (default: current directory)")
    args = parser.parse_args()
    configure_stdio()

    eval_set = json.loads(Path(args.eval_set).read_text(encoding="utf-8"))
    skill_path = Path(args.skill_path)

    if not (skill_path / "SKILL.md").exists():
        print(f"Error: No SKILL.md found at {skill_path}", file=sys.stderr)
        sys.exit(1)

    name, original_description, _ = parse_skill_md(skill_path)
    description = args.description or original_description

    try:
        sandbox_root = _sandbox_root(Path(args.workdir))
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    if args.verbose:
        print(f"Evaluating: {description}", file=sys.stderr)
        print(f"Blocked in the sandbox (fail-fast stand-ins first on PATH): {', '.join(SANDBOX_BLOCKED_COMMANDS)}", file=sys.stderr)
        print(f"Sandboxes under: {sandbox_root} (set {SANDBOX_ROOT_ENV} to override; never the system TEMP)", file=sys.stderr)

    output = run_eval(
        eval_set=eval_set,
        skill_name=name,
        description=description,
        num_workers=args.num_workers,
        timeout=args.timeout,
        project_root=find_project_root(),
        runs_per_query=args.runs_per_query,
        trigger_threshold=args.trigger_threshold,
        model=args.model,
        skill_source=skill_path,
        checkpoint=Path(args.checkpoint) if args.checkpoint else None,
        resume=args.resume,
        sandbox_root=sandbox_root,
    )

    if args.verbose:
        summary = output["summary"]
        print(f"Results: {summary['passed']}/{summary['total']} passed", file=sys.stderr)
        for r in output["results"]:
            status = "PASS" if r["pass"] else "FAIL"
            rate_str = f"{r['triggers']}/{r['runs']}"
            errors = f" errors={r['errors']}" if r["errors"] else ""
            cut = f" (worked to timeout untriggered: {r['timed_out_untriggered']})" if r["timed_out_untriggered"] else ""
            print(f"  [{status}] rate={rate_str} expected={r['should_trigger']}{errors}{cut}: {r['query'][:70]}", file=sys.stderr)
        if summary["errors"]:
            print(
                f"Note: {summary['errors']} run(s) did not complete and were excluded from the rates "
                "(see warnings above).",
                file=sys.stderr,
            )

    # ASCII-escaped on purpose: downstream tools read these files without an
    # explicit encoding, which on a GBK Windows console would mangle raw UTF-8.
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
