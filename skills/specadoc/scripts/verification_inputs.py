"""Content inputs for verification reuse; no commands or configuration discovery."""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import sys
from pathlib import Path


def patterns(field: str) -> list[str]:
    from validate_change import files_patterns
    if not field.strip() or re.fullmatch(r"(?:none|n/a|-)(?:;\s*optional\b.*)?", field.strip(), re.I):
        return []
    paths, invalid = files_patterns(field)
    if invalid:
        raise ValueError("expected backticked paths: " + ", ".join(invalid))
    for value in paths:
        if value.startswith("!") and (len(value) == 1 or any(c in value for c in "*?")):
            raise ValueError(f"expected a literal deletion path: {value}")
        path = Path(value.removeprefix("!"))
        if path.is_absolute() or ".." in path.parts or ".git" in path.parts or "\\" in value:
            raise ValueError(f"unsafe verification path: {value}")
        if not path.resolve().is_relative_to(Path.cwd().resolve()):
            raise ValueError(f"verification path leaves repository: {value}")
    return paths


def path_field(paths: list[str]) -> str:
    return ", ".join(f"`{path}`" for path in paths)


def owned_digests(fields: dict[str, str]) -> dict[str, str]:
    from validate_change import files_field_digests
    from review_snapshot import LOCKFILES, is_derived, _listed_files
    primary = patterns(fields.get("Files", ""))
    derived = patterns(fields.get("Derived files", ""))
    result = files_field_digests(path_field([p.removeprefix("!") for p in primary] + derived), repository_only=True)
    candidates = set(_listed_files(Path.cwd()))
    # Include absent implicit lockfiles too, so their later creation invalidates reuse.
    for value in list(result):
        path = Path(value)
        for lock, manifest in LOCKFILES.items():
            if path.name == manifest:
                candidates.add((path.parent / lock).as_posix())
        if path.suffix in (".json", ".toml") or not path.suffix:
            candidates.add(path.with_suffix(".lock").as_posix())
    for candidate in sorted(candidates):
        if is_derived(candidate, primary, derived):
            result.update(files_field_digests(path_field([candidate]), repository_only=True))
    return result


def capture(fields: dict[str, str], artifact_root: str) -> dict:
    from validate_change import files_field_digests
    from review_snapshot import tree_manifest, _under
    declared = patterns(fields.get("Verification inputs", ""))
    if declared:
        checks = files_field_digests(path_field(declared), repository_only=True)
    else:
        # Unknown dependencies: conservative repository fingerprint, not a guess
        # based on shell syntax. Artifact bookkeeping must not invalidate itself.
        checks = {path: value for path, value in tree_manifest(Path.cwd(), artifact_root).items()
                  if not _under(path, artifact_root)}
    owned = owned_digests(fields)
    for path in (*owned, *checks):
        if not Path(path).resolve().is_relative_to(Path.cwd().resolve()):
            raise ValueError(f"verification path leaves repository: {path}")
    environment = environment_digests()
    return {"version": 1, "owned": owned, "checks": checks,
            "declared": declared, "python": [sys.executable, sys.version],
            "environment": environment, "environment_hash": content_hash(environment)}


# Per-session identity, scratch locations and proxy plumbing differ between
# sessions and hosts without changing what a check verifies.
VOLATILE_ENVIRONMENT = ("PWD", "OLDPWD", "SHLVL", "_", "TMPDIR", "*_TMPDIR", "TMPPREFIX", "SSH_AUTH_SOCK",
                        "XPC_SERVICE_NAME", "XPC_FLAGS", "*PROXY*", "*SESSION_ID", "*SESSIONID", "*_THREAD_ID",
                        "*_PID", "*_SOCKET", "*_TOKEN",
                        # Terminal host and agent runtime variables name the session or pane, never what a
                        # check verifies (7.1-8.2: every new controller saw all accepted tasks as stale on
                        # HC_TERMINAL_ID, HC_SCOPE and CLAUDE_CODE_CHILD_NOTES_DIR).
                        "HC_*", "CLAUDE_CODE_*", "*_TERMINAL_ID")


def environment_patterns() -> tuple[tuple[str, ...], bool]:
    """Project allowlist from `.specadoc.json` verification.environment, else the volatile denylist."""
    from specadoc_config import load_config
    allow = (load_config(Path.cwd()).get("verification") or {}).get("environment")
    return (tuple(allow), True) if allow else (VOLATILE_ENVIRONMENT, False)


def session_neutral(value: str) -> str:
    """Replace this session's scratch directory inside a value with a placeholder.

    A sandboxed session gets its own TMPDIR, so a value built from it, such as
    `PHP_INI_SCAN_DIR=":$TMPDIR/ini"`, differs in every session without changing
    what a check verifies (3.6: each new controller saw accepted tasks as stale).
    """
    scratch = os.environ.get("TMPDIR", "").rstrip("/")
    if len(scratch) <= 1:
        return value
    for form in sorted({scratch, os.path.realpath(scratch)}, key=len, reverse=True):
        value = value.replace(form, "<TMPDIR>")
    return value


def relevant_variable():
    """Predicate: does this variable name count as verifier configuration under the current rules?"""
    selected, allowlist = environment_patterns()
    def relevant(name: str) -> bool:
        return any(fnmatch.fnmatchcase(name.upper(), pattern.upper()) for pattern in selected) == allowlist
    return relevant


def environment_digests() -> dict[str, str]:
    """Short digest per relevant variable name; values are never stored."""
    relevant = relevant_variable()
    return {name: hashlib.sha256(session_neutral(value).encode()).hexdigest()[:16]
            for name, value in sorted(os.environ.items()) if relevant(name)}


def environment_drift(previous: dict, current: dict) -> list[str]:
    """Names of relevant variables whose digest differs; empty when the environment still matches.

    A record made before a variable joined the volatile list still holds its digest; the current rules
    decide, so such a record is not stale for that variable alone.
    """
    before, after = previous.get("environment"), current.get("environment")
    if not isinstance(before, dict) or not isinstance(after, dict):
        return [] if previous.get("environment_hash") == current.get("environment_hash") else ["(unrecorded)"]
    relevant = relevant_variable()
    return sorted(name for name in before.keys() | after.keys()
                  if relevant(name) and before.get(name) != after.get(name))


def content_hash(manifest: dict) -> str:
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
