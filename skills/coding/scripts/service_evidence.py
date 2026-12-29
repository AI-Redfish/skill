#!/usr/bin/env python3
"""Evidence helpers for trusted project adapters; Python 3.10+, no third-party dependencies.

Import LogCursor and input_fingerprint; see references/service-runtime.md for identity and provenance rules.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat


def input_fingerprint(worktree: Path, roots: list[str], *, max_files: int = 20_000,
                      max_bytes: int = 1024**3) -> str:
    """Hash declared inputs (including untracked/ignored inputs); raise on unsafe or incomplete reads."""
    base = worktree.resolve(strict=True)
    if not roots or not isinstance(roots, list):
        raise ValueError("input roots required")
    digest = hashlib.sha256(b"service-inputs-v1\0")
    files = size = 0
    visited: set[Path] = set()

    def record(kind: bytes, path: Path) -> None:
        name = path.relative_to(base).as_posix().encode("utf-8", errors="surrogateescape")
        digest.update(kind + len(name).to_bytes(4, "big") + name)

    def walk(path: Path) -> None:
        nonlocal files, size
        if path in visited:
            return
        visited.add(path)
        if len(visited) > max_files * 2 or path.resolve() != path:
            raise ValueError("input path or inventory out of bounds")
        try:
            before = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            record(b"-", path)
            return
        if stat.S_ISDIR(before.st_mode):
            record(b"D", path)
            for child in sorted(path.iterdir()):
                walk(child)
            if stamp(before) != stamp(path.stat(follow_symlinks=False)):
                raise ValueError("input directory changed")
            return
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("not a regular input")
        files += 1
        size += before.st_size
        if files > max_files or size > max_bytes:
            raise ValueError("input budget exceeded")
        payload = hashlib.sha256()
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            # Windows path and handle stats can represent timestamps at different precision.
            if (before.st_dev, before.st_ino, before.st_size) != (opened.st_dev, opened.st_ino, opened.st_size):
                raise ValueError("input replaced")
            remaining = before.st_size
            while remaining:
                chunk = stream.read(min(remaining, 1024**2))
                if not chunk:
                    raise ValueError("input truncated")
                remaining -= len(chunk)
                payload.update(chunk)
            if stamp(opened) != stamp(os.fstat(stream.fileno())):
                raise ValueError("input changed")
        if stamp(before) != stamp(path.stat(follow_symlinks=False)):
            raise ValueError("input replaced")
        record(b"F", path)
        digest.update((before.st_mode & 0o111).to_bytes(2, "big") + payload.digest())

    for root in sorted(set(roots)):
        path = Path(root)
        if not path.parts or path.anchor or any(part in ("..", ".git") for part in path.parts):
            raise ValueError("declare relative input files or directories")
        walk(base / path)
    return digest.hexdigest()


def stamp(s: os.stat_result) -> tuple[int, ...]:
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_mode


class LogCursor:
    """Ignore bytes present at baseline; incrementally read a bounded window per probe.

    Use only for a dedicated stream, or require an instance-specific marker. Rotation must be
    attributable to this launch; pass allow_rotation=False when a replacement file is ambiguous.
    """

    def __init__(self, path: Path):
        self.tail = b""
        self.anchor = b""
        try:
            with path.open("rb") as stream:
                info = os.fstat(stream.fileno())
                self.identity = info.st_dev, info.st_ino
                self.offset = stream.seek(0, os.SEEK_END)
                stream.seek(max(0, self.offset - 64))
                self.anchor = stream.read(64)
        except FileNotFoundError:
            self.identity = None
            self.offset = 0

    def matches(self, path: Path, marker: bytes, *, allow_rotation: bool = False,
                max_bytes: int = 64 * 1024) -> bool:
        if not 0 < len(marker) <= 4096 or max_bytes < len(marker):
            raise ValueError("invalid marker or read limit")
        try:
            with path.open("rb") as stream:
                info = os.fstat(stream.fileno())
                identity = info.st_dev, info.st_ino
                stream.seek(max(0, self.offset - len(self.anchor)))
                reset = (identity != self.identity or info.st_size < self.offset or
                         stream.read(len(self.anchor)) != self.anchor)
                if reset:
                    # Discard an ambiguous replacement's existing bytes, not just its historical marker.
                    self.offset = 0 if self.identity is None or allow_rotation else info.st_size
                    self.identity = identity
                    self.tail = b""
                stream.seek(self.offset)
                chunk = stream.read(max_bytes)
                self.offset += len(chunk)
                stream.seek(max(0, self.offset - 64))
                self.anchor = stream.read(min(64, self.offset))
        except FileNotFoundError:
            return False
        window = self.tail + chunk
        self.tail = window[1 - len(marker):] if len(marker) > 1 else b""
        return marker in window
