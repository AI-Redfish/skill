#!/usr/bin/env python3
"""Create a GitLab merge request through push options on a normal branch push."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Sequence


class WorkflowError(Exception):
    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


def run_git(repo: Path, args: Sequence[str], *, check: bool = True) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    output = redact(result.stdout.strip())
    if check and result.returncode:
        raise WorkflowError(f"git {' '.join(args[:2])} failed (exit {result.returncode}).\n{output}", 3)
    return output


def redact(value: str) -> str:
    value = re.sub(r"(https?://)[^/@\s]+:[^/@\s]+@", r"\1***@", value)
    value = re.sub(r"(https?://)[^/@\s]+@", r"\1***@", value)
    return value


def require_text(value: str, label: str, *, single_line: bool = False) -> str:
    if not value or not value.strip():
        raise WorkflowError(f"{label} must not be empty.")
    if single_line:
        value = re.sub(r"[\r\n\t]+", " ", value)
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise WorkflowError(f"{label} must not contain control characters.")
    return value.strip()


def remote_sha(repo: Path, remote: str, branch: str) -> str | None:
    output = run_git(repo, ["ls-remote", "--heads", remote, f"refs/heads/{branch}"])
    matches = [line.split()[0] for line in output.splitlines() if line.split()]
    if len(matches) > 1:
        raise WorkflowError(f"Remote returned multiple refs for {branch}.")
    return matches[0] if matches else None


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create a GitLab MR using push options on a normal, non-forced Git push."
    )
    parser.add_argument("--repo", required=True, type=Path, help="local Git repository")
    parser.add_argument("--remote", required=True, help="configured Git remote name")
    parser.add_argument("--source", required=True, help="source branch")
    parser.add_argument("--target", required=True, help="target branch")
    parser.add_argument("--title", required=True, help="merge request title")
    parser.add_argument("--description", required=True, help="single-line merge request description")
    return parser


def execute(args: argparse.Namespace) -> int:
    repo = args.repo.expanduser().resolve()
    if not repo.is_dir() or run_git(repo, ["rev-parse", "--show-toplevel"]) == "":
        raise WorkflowError("--repo must point to a Git worktree.")

    remote = require_text(args.remote, "remote", single_line=True)
    source = require_text(args.source, "source branch", single_line=True)
    target = require_text(args.target, "target branch", single_line=True)
    title = require_text(args.title, "title", single_line=True)
    description = require_text(args.description, "description", single_line=True)
    if remote.startswith("-"):
        raise WorkflowError("Remote name must not start with '-'.")
    if source == target:
        raise WorkflowError("Source and target branches must differ.")
    for label, branch in (("source", source), ("target", target)):
        result = subprocess.run(
            ["git", "check-ref-format", "--branch", branch],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        if result.returncode:
            raise WorkflowError(f"Invalid {label} branch name.")

    configured_remotes = run_git(repo, ["remote"] ).splitlines()
    if remote not in configured_remotes:
        raise WorkflowError(f"Remote '{remote}' is not configured in the repository.")
    current = run_git(repo, ["branch", "--show-current"])
    if current != source:
        raise WorkflowError(f"Current branch is '{current or '(detached HEAD)'}', not source '{source}'.")
    dirty = run_git(repo, ["status", "--porcelain"])
    if dirty:
        raise WorkflowError("Working tree is not clean; commit or otherwise resolve local changes before pushing.")

    local_sha = run_git(repo, ["rev-parse", "HEAD"])
    source_sha = remote_sha(repo, remote, source)
    target_sha = remote_sha(repo, remote, target)
    if target_sha is None:
        raise WorkflowError(f"Remote target branch '{target}' does not exist.")
    if source_sha is not None:
        if local_sha == source_sha:
            raise WorkflowError(
                "Source branch is up-to-date with remote; Git will not send push options. No remote changes were made.",
                4,
            )
        ancestor = subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", source_sha, local_sha],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if ancestor.returncode != 0:
            raise WorkflowError("Local source does not fast-forward the remote source; refusing to rewrite remote history.")

    push_args = [
        "push",
        "-o", "merge_request.create",
        "-o", f"merge_request.target={target}",
        "-o", f"merge_request.title={title}",
        "-o", f"merge_request.description={description}",
        remote,
        f"HEAD:refs/heads/{source}",
    ]
    try:
        output = run_git(repo, push_args)
    except WorkflowError as error:
        print(str(error), file=sys.stderr)
        return 5

    pushed_sha = remote_sha(repo, remote, source)
    if pushed_sha != local_sha:
        raise WorkflowError("Push command succeeded, but remote source SHA does not match local HEAD.", 6)

    print(output or "Push completed.")
    print(f"Verified remote source SHA: {pushed_sha}")
    urls = re.findall(r"https?://[^\s]+/merge_requests/\d+", output)
    if urls:
        print(f"Merge request reported by GitLab: {urls[-1].rstrip('.,')}")
        print("The push response is not an API read-back; verify MR state and branches in GitLab if required.")
        return 0
    print("Push succeeded and source SHA matches, but GitLab did not report an MR URL/IID.", file=sys.stderr)
    print("Do not retry the write automatically; check GitLab for an existing MR.", file=sys.stderr)
    return 6


def main() -> int:
    args = create_parser().parse_args()
    try:
        return execute(args)
    except WorkflowError as error:
        print(f"error: {error}", file=sys.stderr)
        return error.code


if __name__ == "__main__":
    raise SystemExit(main())
