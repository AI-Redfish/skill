#!/usr/bin/env python3
"""Run trigger evaluation for a skill description using the configured Pi CLI.

Each query runs in an isolated temporary project with the skill discoverable at
.agents/skills/<name>. A trigger is recorded only when Pi actually reads the
skill instructions; Claude CLI is not used.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from scripts.utils import parse_skill_md


def find_project_root() -> Path:
    """Return the Git root, without probing/creating a host-specific directory."""
    current = Path.cwd()
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=current,
        capture_output=True, text=True, check=False,
    )
    if result.returncode == 0 and result.stdout.strip():
        return Path(result.stdout.strip())
    return current


def run_single_query(
    query: str,
    skill_name: str,
    skill_description: str,
    timeout: int,
    project_root: str,
    model: str | None = None,
) -> bool:
    """Run a query with the configured Pi CLI and detect an actual skill read."""
    workdir = Path(tempfile.mkdtemp(prefix="skill-creator-eval-"))
    skill_dir = workdir / ".agents" / "skills" / skill_name
    skill_dir.mkdir(parents=True)
    # run_eval passes the tested skill path via the environment so this worker
    # can copy the complete skill (including references/scripts) into isolation.
    source_file_text = os.environ.get("SKILL_CREATOR_EVAL_SKILL_FILE")
    if source_file_text:
        shutil.copytree(Path(source_file_text).parent, skill_dir, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))
    else:
        indented_desc = "\n  ".join(skill_description.split("\n"))
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {skill_name}\ndescription: |\n  {indented_desc}\n---\n",
            encoding="utf-8",
        )

    try:
        pi = shutil.which("pi") or shutil.which("pi.cmd")
        if not pi:
            raise RuntimeError("Pi CLI not found; trigger evaluation requires the configured Pi runtime")
        cmd = [pi, "--no-session", "--no-mcp", "--approve", "--mode", "json", "--print", query]
        if model:
            cmd.extend(["--model", model])
        env = os.environ.copy()
        env.pop("CLAUDECODE", None)
        env["PYTHONUTF8"] = "1"
        argv = subprocess.list2cmdline(cmd) if os.name == "nt" else cmd
        process = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=workdir,
            env=env,
            shell=os.name == "nt",
        )
        try:
            stdout, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # Windows: the .cmd wrapper spawns node as a child; kill the tree.
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                               capture_output=True, check=False)
            process.kill()
            process.wait()
            return False
        output = stdout.decode("utf-8", errors="replace")
        skill_file = os.path.normcase(str((skill_dir / "SKILL.md").resolve()))
        for line in output.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") != "tool_execution_start":
                continue
            if event.get("toolName") not in {"read", "Read"}:
                continue
            args = event.get("args", {})
            raw_path = args.get("path") or args.get("file_path") or ""
            candidate = Path(raw_path)
            if not candidate.is_absolute():
                candidate = workdir / candidate
            try:
                normalized = os.path.normcase(str(candidate.resolve()))
            except (OSError, ValueError):
                normalized = os.path.normcase(str(raw_path))
            if normalized == skill_file:
                return True
        return False
    except subprocess.TimeoutExpired:
        return False
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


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
) -> dict:
    """Run the full eval set and return results."""
    results = []

    with ProcessPoolExecutor(max_workers=num_workers) as executor:
        future_to_info = {}
        for item in eval_set:
            for run_idx in range(runs_per_query):
                future = executor.submit(
                    run_single_query,
                    item["query"],
                    skill_name,
                    description,
                    timeout,
                    str(project_root),
                    model,
                )
                future_to_info[future] = (item, run_idx)

        query_triggers: dict[str, list[bool]] = {}
        query_items: dict[str, dict] = {}
        for future in as_completed(future_to_info):
            item, _ = future_to_info[future]
            query = item["query"]
            query_items[query] = item
            if query not in query_triggers:
                query_triggers[query] = []
            try:
                query_triggers[query].append(future.result())
            except Exception as e:
                print(f"Warning: query failed: {e}", file=sys.stderr)
                query_triggers[query].append(False)

    for query, triggers in query_triggers.items():
        item = query_items[query]
        trigger_rate = sum(triggers) / len(triggers)
        should_trigger = item["should_trigger"]
        if should_trigger:
            did_pass = trigger_rate >= trigger_threshold
        else:
            did_pass = trigger_rate < trigger_threshold
        results.append({
            "query": query,
            "should_trigger": should_trigger,
            "trigger_rate": trigger_rate,
            "triggers": sum(triggers),
            "runs": len(triggers),
            "pass": did_pass,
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
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Run trigger evaluation for a skill description")
    parser.add_argument("--eval-set", required=True, help="Path to eval set JSON file")
    parser.add_argument("--skill-path", required=True, help="Path to skill directory")
    parser.add_argument("--description", default=None, help="Override description to test")
    parser.add_argument("--num-workers", type=int, default=10, help="Number of parallel workers")
    parser.add_argument("--timeout", type=int, default=30, help="Timeout per query in seconds")
    parser.add_argument("--runs-per-query", type=int, default=3, help="Number of runs per query")
    parser.add_argument("--trigger-threshold", type=float, default=0.5, help="Trigger rate threshold")
    parser.add_argument("--model", default=None, help="Model to use for claude -p (default: user's configured model)")
    parser.add_argument("--verbose", action="store_true", help="Print progress to stderr")
    args = parser.parse_args()

    eval_set = json.loads(Path(args.eval_set).read_text())
    skill_path = Path(args.skill_path)

    if not (skill_path / "SKILL.md").exists():
        print(f"Error: No SKILL.md found at {skill_path}", file=sys.stderr)
        sys.exit(1)

    name, original_description, content = parse_skill_md(skill_path)
    description = args.description or original_description
    project_root = find_project_root()

    if args.verbose:
        print(f"Evaluating: {description}", file=sys.stderr)

    # Workers copy the complete skill into an isolated temp project for each query.
    os.environ["SKILL_CREATOR_EVAL_SKILL_FILE"] = str((skill_path / "SKILL.md").resolve())
    try:
        output = run_eval(
            eval_set=eval_set,
            skill_name=name,
            description=description,
            num_workers=args.num_workers,
            timeout=args.timeout,
            project_root=project_root,
            runs_per_query=args.runs_per_query,
            trigger_threshold=args.trigger_threshold,
            model=args.model,
        )
    finally:
        os.environ.pop("SKILL_CREATOR_EVAL_SKILL_FILE", None)

    if args.verbose:
        summary = output["summary"]
        print(f"Results: {summary['passed']}/{summary['total']} passed", file=sys.stderr)
        for r in output["results"]:
            status = "PASS" if r["pass"] else "FAIL"
            rate_str = f"{r['triggers']}/{r['runs']}"
            print(f"  [{status}] rate={rate_str} expected={r['should_trigger']}: {r['query'][:70]}", file=sys.stderr)

    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
