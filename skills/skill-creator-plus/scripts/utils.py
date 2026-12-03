"""Shared utilities for skill-creator scripts."""

import json
from datetime import date
from pathlib import Path


def parse_skill_md(skill_path: Path) -> tuple[str, str, str]:
    """Parse a SKILL.md file, returning (name, description, full_content)."""
    content = (skill_path / "SKILL.md").read_text(encoding="utf-8-sig")
    name, description = parse_frontmatter(content)
    return name, description, content


def parse_frontmatter(content: str) -> tuple[str, str]:
    """Return (name, description) from SKILL.md text."""
    lines = _split_lines(content)[0]

    if lines[0].strip() != "---":
        raise ValueError("SKILL.md missing frontmatter (no opening ---)")

    end_idx = None
    for i, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            end_idx = i
            break

    if end_idx is None:
        raise ValueError("SKILL.md missing frontmatter (no closing ---)")

    name = ""
    description = ""
    frontmatter_lines = lines[1:end_idx]
    i = 0
    while i < len(frontmatter_lines):
        line = frontmatter_lines[i]
        if line.startswith("name:"):
            name = line[len("name:"):].strip().strip('"').strip("'")
        elif line.startswith("description:"):
            value = line[len("description:"):].strip()
            # Handle YAML multiline indicators (>, |, >-, |-)
            if value in (">", "|", ">-", "|-"):
                continuation_lines: list[str] = []
                i += 1
                while i < len(frontmatter_lines) and (frontmatter_lines[i].startswith("  ") or frontmatter_lines[i].startswith("\t")):
                    continuation_lines.append(frontmatter_lines[i].strip())
                    i += 1
                description = " ".join(continuation_lines)
                continue
            else:
                description = _unquote_scalar(value)
        i += 1

    return name, description


def _unquote_scalar(value: str) -> str:
    """Read a frontmatter value the way Pi does (it parses the block as YAML).

    A double-quoted scalar carries backslash escapes (``\\"``, ``\\n``), which a
    plain ``strip('"')`` would leave in the text; JSON is the subset of YAML
    double-quoted scalars that skills actually use, so decode it as such.
    """
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        try:
            return json.loads(value)
        except ValueError:
            return value[1:-1]
    return value.strip("'\"")


def replace_frontmatter_description(content: str, description: str) -> str:
    """Return ``content`` with the frontmatter ``description`` replaced.

    Every other line is left untouched, including the newline style. The new
    value is written as a double-quoted YAML scalar (a JSON string), so it stays
    on one line whatever the text contains and keeps non-ASCII readable.
    """
    lines, newline = _split_lines(content)

    if lines[0].strip() != "---":
        raise ValueError("SKILL.md missing frontmatter (no opening ---)")

    end_idx = None
    for i, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            end_idx = i
            break

    if end_idx is None:
        raise ValueError("SKILL.md missing frontmatter (no closing ---)")

    replacement = f"description: {json.dumps(description, ensure_ascii=False)}"
    frontmatter = lines[1:end_idx]
    start = next((i for i, line in enumerate(frontmatter) if line.startswith("description:")), None)
    if start is None:
        frontmatter.insert(0, replacement)
    else:
        stop = start + 1
        value = frontmatter[start][len("description:"):].strip()
        # A block scalar (or an empty value) continues on indented lines.
        if value in (">", "|", ">-", "|-", ""):
            while stop < len(frontmatter) and (frontmatter[stop].startswith((" ", "\t"))):
                stop += 1
        frontmatter[start:stop] = [replacement]

    return newline.join([lines[0], *frontmatter, *lines[end_idx:]])


def _split_lines(content: str) -> tuple[list[str], str]:
    """Split on the file's own newline style so text can be rebuilt unchanged."""
    newline = "\r\n" if "\r\n" in content else "\n"
    return content.split(newline), newline


def dated_out_dir(workdir: Path, *parts: str) -> Path:
    """Return (and create) ``<workdir>/.agents/out/YYYYMMDD/<parts...>`` — the non-hosted output root (rules 3, 6, 10-12).

    Raises ``OSError`` when the directory cannot be created; callers decide whether that is fatal.
    """
    # absolute(), not resolve(): keep the caller's spelling (Windows 8.3 names, symlinks) so returned paths compare equal.
    root = Path(workdir).expanduser().absolute() / ".agents" / "out" / date.today().strftime("%Y%m%d")
    for part in parts:
        root = root / part
    root.mkdir(parents=True, exist_ok=True)
    return root


def configure_stdio() -> None:
    """Keep stdout/stderr encodings (PYTHONUTF8=1 gives UTF-8) but never crash on a print.

    Verbose logs echo user queries; under a GBK console a character outside the
    code page would otherwise raise UnicodeEncodeError after the work is done.
    """
    import sys

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace")
            except (ValueError, OSError):
                pass
