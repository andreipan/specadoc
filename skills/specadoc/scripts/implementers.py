"""Implementers of a changed interface that no task's Files names (`.specadoc.json` `implementers`).

8.3 (eb32973d): 6 of 10 scope amendments added one implementer each, mostly a test double under
`tests/`, that the plan's Files left out; the controller found them with `rg` one at a time.
The check runs at plan time, before approval, and only when the project configures it:

    "implementers": {"declares": "^\\s*(?:interface|abstract\\s+class)\\s+(\\w+)",
                     "uses": "\\b(?:implements|extends)\\b[^{;]*\\b{name}\\b",
                     "paths": ["src", "tests"], "glob": "*.php"}

`declares` finds the names a listed file declares (group 1); `uses` with `{name}` finds the files
that implement or extend one. A task that keeps the other implementers unchanged says so in
`- **Implementers:** <why>`.
"""
from __future__ import annotations

import fnmatch
import re
from pathlib import Path

KEYS = {"declares", "uses", "paths", "glob"}
SKIP_DIRS = {".git", "vendor", "node_modules"}


def validate(value: object) -> None:
    if not isinstance(value, dict) or set(value) != KEYS:
        raise ValueError("implementers: expected an object with declares, uses, paths and glob")
    if not all(isinstance(value[key], str) and value[key].strip() for key in ("declares", "uses", "glob")):
        raise ValueError("implementers: declares, uses and glob must be nonempty strings")
    if "{name}" not in value["uses"]:
        raise ValueError("implementers.uses: expected a {name} placeholder")
    paths = value["paths"]
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p.strip() for p in paths):
        raise ValueError("implementers.paths: expected a nonempty list of directories")
    try:
        if re.compile(value["declares"], re.M).groups < 1:
            raise ValueError("implementers.declares: expected a capture group for the name")
        re.compile(value["uses"].replace("{name}", "Name"))
    except re.error as exc:
        raise ValueError(f"implementers: invalid regular expression: {exc}") from exc


def covered(path: str, patterns: list[str]) -> bool:
    return any(path == p or path.startswith(p + "/") or fnmatch.fnmatch(path, p) for p in patterns)


def candidates(root: Path, config: dict) -> list[Path]:
    found = []
    for base in config["paths"]:
        directory = root / base
        if not directory.is_dir():
            continue
        for path in directory.rglob(config["glob"]):
            if path.is_file() and not SKIP_DIRS & set(path.relative_to(root).parts):
                found.append(path)
    return found


def missing(tasks: list[tuple[str, list[str], bool]], root: Path, config: dict) -> list[tuple[str, str, list[str]]]:
    """(task, declared name, uncovered implementer paths) for each task's literal Files entries.

    `tasks` holds (task id, Files patterns, exempt); every task's Files covers an implementer."""
    declares = re.compile(config["declares"], re.M)
    everything = [pattern for _, patterns, _ in tasks for pattern in patterns]
    files: list[Path] | None = None
    texts: dict[Path, str] = {}
    result = []
    for task, patterns, exempt in tasks:
        if exempt:
            continue
        for pattern in patterns:
            source = root / pattern
            if any(c in pattern for c in "*?") or not source.is_file():
                continue
            names = declares.findall(source.read_text(encoding="utf-8", errors="replace"))
            for name in dict.fromkeys(names):
                if files is None:
                    files = candidates(root, config)
                uses = re.compile(config["uses"].replace("{name}", re.escape(name)))
                hits = []
                for path in files:
                    if path not in texts:
                        texts[path] = path.read_text(encoding="utf-8", errors="replace")
                    relative = path.relative_to(root).as_posix()
                    if relative != pattern and uses.search(texts[path]) and not covered(relative, everything):
                        hits.append(relative)
                if hits:
                    result.append((task, name, sorted(hits)))
    return result
