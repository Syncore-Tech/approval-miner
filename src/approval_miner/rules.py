"""Permission rules in Claude Code syntax, and whether one matches a call."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import shell
from .model import Call

EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
_RULE = re.compile(r"^([A-Za-z_][\w-]*)(?:\((.+)\))?$", re.S)

# Commands Claude Code runs without asking when they stay in the working directory.
_READ_ONLY = frozenset("ls cat echo pwd head tail grep wc which diff stat du cd".split())
_READ_ONLY_GIT = frozenset("status log diff show blame".split())


@dataclass(frozen=True)
class Rule:
    tool: str
    spec: str = ""

    @classmethod
    def parse(cls, text: str) -> Rule:
        m = _RULE.match(text.strip())
        if not m:
            raise ValueError(f"not a permission rule: {text!r}")
        rule = cls(m[1], m[2] or "")
        if rule.tool in ("Edit", "Read") and not rule.spec.startswith("//"):
            raise ValueError("path rules must be absolute here, e.g. Edit(//home/me/app/src/**)")
        if rule.tool == "WebFetch" and not rule.spec.startswith("domain:"):
            raise ValueError("WebFetch rules need a domain, e.g. WebFetch(domain:example.com)")
        if rule.tool == "Bash" and rule.spec.strip(" *:") == "":
            raise ValueError("refusing a rule that matches every shell command")
        if rule.tool in ("Write", "MultiEdit", "NotebookEdit"):
            raise ValueError("use Edit(...) for every tool that writes files")
        return rule

    def __str__(self) -> str:
        return f"{self.tool}({self.spec})" if self.spec else self.tool

    @property
    def wildcard(self) -> bool:
        return "*" in self.spec

    def matches(self, tool: str, unit: str) -> bool:
        if tool != self.tool:
            return False
        if not self.spec:
            return True
        if tool == "Bash":
            return _bash(self.spec, unit)
        if tool in ("Edit", "Read"):
            return _path(self.spec[1:], unit)
        return self.spec == unit


def _bash(spec: str, command: str) -> bool:
    if spec.endswith(":*"):
        spec = spec[:-2] + " *"
    if "*" not in spec:
        return spec == command
    if spec.endswith(" *") and spec.count("*") == 1 and command == spec[:-2]:
        return True
    pattern = ".*".join(re.escape(p) for p in spec.split("*"))
    return re.fullmatch(pattern, command, re.S) is not None


def _path(spec: str, path: str) -> bool:
    if spec.endswith("/**"):
        return path.startswith(spec[:-2])
    return spec == path


def units(call: Call) -> tuple[str, list[str]] | None:
    """The rule tool for a call and every part of it that a rule must cover.

    None means no rule can be written for it.
    """
    i = call.input
    if call.tool == "Bash":
        parts = shell.split(str(i.get("command", "")))
        return ("Bash", parts) if parts else None
    if call.tool in EDIT_TOOLS or call.tool == "Read":
        path = str(i.get("file_path") or i.get("notebook_path") or "")
        if not path or not posixpath.isabs(posixpath.join(call.cwd, path)):
            return None
        path = posixpath.join(call.cwd, path)
        return ("Read" if call.tool == "Read" else "Edit"), [posixpath.normpath(path)]
    if call.tool == "WebFetch":
        try:
            host = urlsplit(str(i.get("url", ""))).hostname
        except ValueError:
            host = None
        return ("WebFetch", [f"domain:{host}"]) if host else None
    if call.tool == "WebSearch" or call.tool.startswith("mcp__"):
        return call.tool, [""]
    return None


def never_prompts(command: str) -> bool:
    """True for a simple command that Claude Code itself treats as read-only."""
    toks = shell.tokens(command)
    if not toks:
        return False
    outside = any(t.startswith(("/", "~")) or ".." in t.split("/") or "$" in t for t in toks[1:])
    if outside:
        return False
    if toks[0] == "git":
        return (
            len(toks) > 1
            and toks[1] in _READ_ONLY_GIT
            and not any(t.startswith(("--output", "--ext-diff", "--textconv")) for t in toks)
        )
    return toks[0] in _READ_ONLY


# Certain to prompt unless a rule allows them, whatever mode or version is used.
_SURE_TO_PROMPT = {
    tuple(p.split())
    for p in """sudo|curl|wget|ssh|scp|make|pytest|git push|git commit|git reset|git clean|git rebase
    |git merge|git pull|git fetch|npm ci|npm install|npm test|npm run|npm publish|pnpm install|pnpm test
    |pnpm run|yarn install|yarn test|yarn run|cargo build|cargo test|cargo run|go build|go test|go run
    |docker run|docker build|docker push|docker exec|kubectl apply|kubectl delete|terraform apply
    |terraform destroy|npx|gh pr create|docker compose up""".split("|")
}


def may_allow(call: Call, allow: list[Rule]) -> list[Rule]:
    """The rules that could, together, let ``call`` run unasked. Empty if none can.

    Used for calls a person refused, so every doubt counts as "it could": Claude
    Code knows more read-only commands and strips more wrappers than we do.
    """
    if call.tool in ("Read", "Grep", "Glob", "LS"):
        path = str(call.input.get("file_path") or call.input.get("path") or ".")
        return _path_rules([posixpath.normpath(posixpath.join(call.cwd, path))], allow)
    if call.tool != "Bash":
        return cover(call, allow) or []
    command = str(call.input.get("command", ""))
    # Read and Edit rules also decide about files a shell command names.
    used = _path_rules(shell.paths(command, call.cwd), allow)
    parts = shell.split(command)
    for part in parts or shell.fragments(command):
        variants = shell.forms(part)
        hits = [r for r in allow if any(r.matches("Bash", v) for v in variants)]
        if parts and not hits and _sure_to_prompt(part):
            return []
        used += [r for r in hits if r not in used]
    return used


def _path_rules(paths: list[str], allow: list[Rule]) -> list[Rule]:
    def touches(rule: Rule, path: str) -> bool:
        spec = rule.spec[1:]
        folder = spec[:-2] if spec.endswith("/**") else ""
        if path.endswith("*"):
            start = path[:-1]
            return spec.startswith(start) or bool(folder) and start.startswith(folder)
        return _path(spec, path) or path.rstrip("/") + "/" == folder

    return [r for r in allow if r.tool in ("Edit", "Read") and any(touches(r, p) for p in paths)]


def _sure_to_prompt(part: str) -> bool:
    toks = shell.tokens(part)
    if any(t in ("--help", "-h", "--version", "--dry-run") for t in toks):
        return False
    return any(tuple(toks[:n]) in _SURE_TO_PROMPT for n in (1, 2, 3))


def cover(call: Call, allow: list[Rule]) -> list[Rule] | None:
    """The rules that together would let ``call`` run unasked, or None.

    Strict: used to count prompts saved, so a doubt counts as "it would not".
    """
    found = units(call)
    if not found:
        return None
    tool, parts = found
    used: list[Rule] = []
    for part in parts:
        if tool == "Bash" and never_prompts(part):
            continue
        rule = next((r for r in allow if r.matches(tool, part)), None)
        if rule is None:
            return None
        if rule not in used:
            used.append(rule)
    # Nothing but read-only parts, yet it did prompt: the reason is not one a
    # rule of ours would remove.
    return used or None
