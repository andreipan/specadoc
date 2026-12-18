"""Prepare an orchestrator transition or a controller's step-specific input."""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from coordination_log import capsule, entries

# The orchestrator hands over to a successor from here. 8.3: orch-2 noted "hand over at ~150k" and
# launched controllers up to 221k; `brief` now refuses at this size, so the next launch waits for it.
HANDOFF_CONTEXT = 150_000


def transition(log, tokens, short=False, controllers=None, stack=None, action=None):
    if tokens < 0:
        raise ValueError("report the observed context")
    if short or tokens < HANDOFF_CONTEXT:
        return {"action": "continue", "tokens": tokens}
    if not (controllers and stack and action):
        raise ValueError("successor needs --controllers, --stack and --next")
    return {"action": "successor", "tokens": tokens, "brief": capsule(log),
            "controllers": controllers, "stack": stack, "next": action,
            "measurement": "Include successor startup and reload in the same step."}


def observed_context(tokens):
    """The orchestrator's context: the reported count, else its own Claude transcript, else None."""
    if tokens is not None:
        return tokens
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "specadoc" / "scripts"))
    try:
        from collect_tokens import claude_context_tokens, current_claude_transcript
    except ImportError:
        return None
    transcript = current_claude_transcript()
    return claude_context_tokens(transcript) if transcript else None


def research_input(path):
    if not path.is_file():
        return {"action": "independent research"}
    block = re.search(r"^## Scout evidence\s+\x60{3}json\s+(.*?)\s+\x60{3}", path.read_text(), re.M | re.S)
    if not block:
        return {"action": "independent research", "source": str(path)}
    try:
        evidence = json.loads(block[1])
        fields = ("facts", "contracts", "assumptions", "dependencies", "questions")
        if not isinstance(evidence, dict) or not all(isinstance(evidence.get(k), list) for k in fields):
            raise ValueError
        if not isinstance(evidence.get("files"), dict) or not evidence["files"] or not evidence["facts"]:
            raise ValueError
        if not all(isinstance(f, dict) and f.get("claim") and f.get("source") for f in evidence["facts"]):
            raise ValueError
        stale = []
        for name, checksum in evidence["files"].items():
            file = Path(name)
            if (file.is_absolute() or not file.resolve().is_relative_to(Path.cwd().resolve())
                    or not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != checksum):
                stale.append(name)
    except (OSError, ValueError, TypeError):
        return {"action": "independent research", "source": str(path)}
    return {"action": "recheck changed files, dependencies, disputed and incomplete claims; investigate gaps",
            "changed": stale, "evidence": evidence}


def section_range(path, heading):
    """`path:first-last` (1-based) of a Markdown section: its heading up to the next heading of the same
    or a higher level, outside code fences. 8.3: every controller read controllers.md (~29 times) and
    known-facts.md (19 times, 119 KB) whole for one section each."""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    fenced, start, level = False, None, 0
    for number, line in enumerate(lines, 1):
        if line.startswith("```"):
            fenced = not fenced
            continue
        match = None if fenced else re.match(r"(#{1,6})\s+(.*?)\s*$", line)
        if not match:
            continue
        if start is not None and len(match[1]) <= level:
            return f"{path}:{start}-{number - 1}"
        if start is None and match[2] == heading:
            start, level = number, len(match[1])
    if start is None:
        raise ValueError(f"no section {heading!r} in {path}")
    return f"{path}:{start}-{len(lines)}"


def prepare(log, step, slug, mandate, decisions, dependencies, facts, contracts, source, report, sections=()):
    directory = log.parent
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", step):
        raise ValueError("invalid step")
    standing = directory / "brief.md"
    research = directory / "research" / (step + ".md")
    for path in [standing, facts, source, *contracts]:
        if not path.is_file():
            raise ValueError(f"missing input {path}")
    rows = entries(log)
    index = dict(rows)
    if len(index) != len(rows):
        raise ValueError("duplicate decision number")
    selected = dict.fromkeys([mandate, *decisions])
    for key, body in rows:
        if re.search(r"(?<![\w.])" + re.escape(step) + r"(?![\w.])", body.splitlines()[0]):
            selected[key] = None
    missing = selected.keys() - index.keys()
    if missing:
        raise ValueError(f"unknown decisions: {sorted(missing)}")
    refs = Path(__file__).resolve().parents[1] / "references"
    known = ({"read": [section_range(facts, name) for name in sections],
              "rule": "read these ranges only; the other sections serve other steps"} if sections else str(facts))
    return dict(step=step, slug=slug, standing=str(standing), mandate=mandate, record=str(log),
                decisions={key: index[key] for key in selected}, source=str(source),
                known_facts=known, contracts=list(map(str, contracts)), dependencies=dependencies,
                scout=research_input(research), research=str(research) if research.exists() else None,
                authority="Read standing constraints and mandate in full. Escalate conflicts, new scope "
                          "and decisions outside the mandate before acting.",
                envelope=section_range(refs / "controllers.md", "Report and decision envelope"),
                report=report, checkpoints=section_range(refs / "controller-brief.md", "Controller receipt protocol"),
                next=f"specadoc_step.py bootstrap {slug} --phase propose --brief <this file>")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    entry = commands.add_parser("context")
    entry.add_argument("log", type=Path)
    entry.add_argument("--tokens", type=int, required=True)
    entry.add_argument("--short", action="store_true")
    for name in ("controllers", "stack", "next"):
        entry.add_argument("--" + name)
    brief = commands.add_parser("brief")
    brief.add_argument("log", type=Path)
    brief.add_argument("step")
    brief.add_argument("slug")
    for field in ("mandate", "report", "facts", "source"):
        brief.add_argument("--" + field, required=True, type=Path if field in ("facts", "source") else str)
    brief.add_argument("--decision", action="append", default=[])
    brief.add_argument("--dependency", action="append", default=[])
    brief.add_argument("--contract", action="append", default=[], type=Path)
    brief.add_argument("--facts-section", action="append", default=[], metavar="HEADING",
                       help="Known-facts section this step needs (repeat); the brief gives line ranges")
    brief.add_argument("--context-tokens", type=int, help="This orchestrator's observed context "
                                                           "(default: its own Claude transcript)")
    args = parser.parse_args()
    try:
        if args.command == "context":
            data = transition(args.log, args.tokens, args.short, args.controllers, args.stack, args.next)
        else:
            tokens = observed_context(args.context_tokens)
            if tokens is not None and tokens >= HANDOFF_CONTEXT:
                raise ValueError(f"orchestrator context is {tokens} tokens, at least {HANDOFF_CONTEXT // 1000}k: "
                                 "hand over first (controller.py context <record> --tokens <n> --controllers ... "
                                 "--stack ... --next ...); the successor launches this controller")
            data = prepare(args.log, args.step, args.slug, args.mandate, args.decision, args.dependency,
                           args.facts, args.contract, args.source, args.report, args.facts_section)
        print(json.dumps(data, ensure_ascii=False, indent=2))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
