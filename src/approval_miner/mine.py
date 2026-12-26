"""Find rules worth proposing in a history of approvals and refusals."""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from dataclasses import dataclass, field

from . import shell
from .model import APPROVED, REFUSED, Call, has_secret
from .rules import Rule, may_allow, never_prompts, units

# Never proposed, however often they were approved. No such list can be complete;
# it is here to stop the obvious ones, and a person reviews the rest.
_NEVER = frozenset(
    """rm rmdir rimraf unlink shred dd mkfs sudo gsudo su doas pkexec runuser eval exec source . kill pkill
    killall shutdown reboot halt chmod chown chgrp ssh crontab at batch launchctl systemctl security
    truncate""".split()
)
# These run another command, which would escape the checks on its name.
_RUNNERS = frozenset(
    """time timeout nice nohup stdbuf command builtin noglob nocorrect xargs env setsid flock ionice watch
    busybox toybox script parallel strace ltrace caffeinate chroot nsenter unshare tmux screen direnv devbox
    mise chrt taskset faketime unbuffer proxychains gtimeout gnice gstdbuf gnohup genv gxargs sshpass
    cross-env dotenv doppler op aws-vault chronic entr fakeroot firejail bwrap systemd-run xvfb-run rlwrap
    nix-shell""".split()
)
_SHELL = re.compile(r"^(?:ba|z|da|a|k|mk|pdk|c|tc|fi|xon|el|nu|pw)?sh$|^(?:elvish|nu|powershell|cmd)$")
_INTERPRETERS = frozenset(
    "python pypy node nodejs deno bun ruby perl php lua luajit Rscript julia osascript tclsh awk gawk".split()
)
# As a word right after the program, for any program.
_DESTRUCTIVE = frozenset(
    """publish unpublish delete destroy drop purge prune apply terminate clean clear filter-branch filter-repo
    config update-ref reflog restore uninstall login token""".split()
)
# For these the verb comes later: gh repo delete, docker volume rm.
_NESTED_VERBS = frozenset("docker podman kubectl helm gh glab aws gcloud az brew".split())
_RUN_WORDS = frozenset("exec run x dlx ssh shell develop".split())
_PLAIN_NAME = re.compile(r"^[\w./+-]+$")
_PLAIN_REF = re.compile(r"^[\w./][\w./-]*$")
_GIT_FORCE = re.compile(
    r"^(?:-[a-zA-Z]*[fD][a-zA-Z]*|--force.*|--hard|--no-verify|--discard-changes|--output.*)$"
)

# Only these get a wildcard without a "broad" label. The key is the literal prefix.
_WILDCARD_OK = {
    tuple(p.split())
    for p in """git add|npm test|pnpm test|yarn test|cargo build|cargo test|cargo check|cargo clippy|cargo fmt
    |go build|go test|go vet|docker ps|docker images|docker logs|docker inspect
    |docker compose ps|docker compose logs|kubectl get|kubectl describe|kubectl logs
    |gh pr view|gh pr list|gh pr diff|gh pr checks|gh issue view|gh issue list|gh run view
    |gh run list|pytest|python -m pytest|python3 -m pytest|uv run pytest|ruff check|ruff format
    |mypy|tsc|eslint|prettier|black|jest|vitest|mkdir|touch|terraform fmt|terraform validate""".split("|")
}
_SCRIPT_RUNNERS = {("npm", "run"), ("pnpm", "run"), ("yarn", "run"), ("bun", "run")}
# The arguments decide what these do, so a wildcard would allow almost anything.
_EXACT_ONLY = _INTERPRETERS | frozenset(
    """git npm pnpm yarn bun npx bunx pipx pip pip3 uv uvx poetry cargo go docker podman kubectl helm
    gh glab aws gcloud az terraform make just gcc clang cc
    curl wget scp rsync nc find sed awk tee mv cp ln tar unzip open brew apt apt-get psql mysql
    sqlite""".split()
)
_HAS_SUBCOMMANDS = frozenset(
    """git npm pnpm yarn pip uv poetry cargo go docker podman kubectl helm gh glab aws gcloud az
    terraform brew apt apt-get""".split()
)
# Besides these, anything whose name or folder starts with a dot.
_SENSITIVE_FILE = re.compile(
    r"^(?:Jenkinsfile|CLAUDE\.md|AGENTS\.md|id_[a-z0-9]+(?:\.pub)?|.*\.(?:env|pem|key|p12|pfx|keystore)"
    r"|.*(?:credential|secret).*)$",
    re.I,
)


@dataclass
class Candidate:
    rule: Rule
    effect: str = "allow"
    risk: str = "narrow"  # narrow: one exact thing; pattern: known-safe shape; broad: look twice
    calls: list[Call] = field(default_factory=list)

    @property
    def sessions(self) -> int:
        return len({c.session for c in self.calls})


@dataclass
class Result:
    candidates: list[Candidate]
    vetoed: list[tuple[Rule, Call]]


def mine(
    calls: list[Call],
    project: str = "",
    min_count: int = 3,
    min_sessions: int = 2,
    existing: tuple[Rule, ...] = (),
) -> Result:
    """``existing`` are rules already in force, which new ones must not combine badly with."""
    approved = [c for c in calls if c.decision == APPROVED]
    refused = [c for c in calls if c.decision == REFUSED]
    vetoed: list[tuple[Rule, Call]] = []

    def enough(cand: Candidate) -> bool:
        return len(cand.calls) >= min_count and cand.sessions >= min_sessions

    exact: dict[Rule, Candidate] = {}
    wide: dict[Rule, Candidate] = {}
    variants: dict[Rule, set[str]] = defaultdict(set)
    for call in approved:
        found = units(call)
        if not found:
            continue
        tool, parts = found
        for part in dict.fromkeys(parts):
            for pool, made in ((exact, _exact(tool, part, project)), (wide, _wide(tool, part, project))):
                if made is None:
                    continue
                rule, risk = made
                pool.setdefault(rule, Candidate(rule, risk=risk)).calls.append(call)
                variants[rule].add(part)

    chosen: list[Candidate] = []
    # Longest first, so src/api/** is preferred over src/** when it is enough.
    for cand in sorted(wide.values(), key=lambda c: -len(c.rule.spec)):
        # One variant seen many times needs only the exact rule.
        if len(variants[cand.rule]) < 2 or not enough(cand):
            continue
        blocker = _refused_by_itself(cand.rule, refused)
        if blocker:
            vetoed.append((cand.rule, blocker))
        elif not all(any(c.rule.matches(cand.rule.tool, v) for c in chosen) for v in variants[cand.rule]):
            chosen.append(cand)
    for cand in exact.values():
        part = next(iter(variants[cand.rule]))
        if not enough(cand) or any(c.rule.matches(cand.rule.tool, part) for c in chosen):
            continue
        blocker = _refused_by_itself(cand.rule, refused)
        if blocker:
            vetoed.append((cand.rule, blocker))
        else:
            chosen.append(cand)

    chosen = [c for c in chosen if c.rule not in existing]
    # Rules can be fine alone and still add up to something that was refused.
    for call in refused:
        while used := may_allow(call, [*existing, *(c.rule for c in chosen)]):
            if not any(c.rule in used for c in chosen):
                break  # the existing rules do this by themselves
            weakest = min((c for c in chosen if c.rule in used), key=lambda c: len(c.calls))
            chosen.remove(weakest)
            vetoed.append((weakest.rule, call))

    chosen += _ask(refused, approved)
    chosen.sort(key=lambda c: (c.effect, -len(c.calls), str(c.rule)))
    return Result(chosen, vetoed)


def _refused_by_itself(rule: Rule, refused: list[Call]) -> Call | None:
    return next((call for call in refused if may_allow(call, [rule])), None)


def _exact(tool: str, part: str, project: str) -> tuple[Rule, str] | None:
    if tool == "Bash":
        # "*" is always a wildcard in a rule and brackets end one, so a command
        # that contains them cannot be written down exactly.
        if never_prompts(part) or len(part) > 200 or any(c in part for c in "*()\\\n"):
            return None
        if has_secret(part) or not _proposable(part):
            return None
        return Rule("Bash", part), "narrow"
    if tool in ("Edit", "Read"):
        if _sensitive(part, project) or any(c in part for c in "*?[]()!\\"):
            return None
        return Rule(tool, "/" + part), "narrow"
    if tool.startswith("mcp__"):
        return Rule(tool), "broad"  # every argument is allowed
    return Rule(tool, part), "narrow"


def _wide(tool: str, part: str, project: str) -> tuple[Rule, str] | None:
    if tool == "Bash":
        toks = shell.tokens(part)
        if never_prompts(part) or not _proposable(part):
            return None
        prefix, risk = _prefix(toks)
        # The rule is matched against the raw text, so quoting must not hide in it.
        if not prefix or not (part + " ").startswith(prefix + " ") or any(c in prefix for c in "*()\\$"):
            return None
        return Rule("Bash", prefix + " *"), risk
    if tool in ("Edit", "Read") and project and part.startswith(project.rstrip("/") + "/"):
        rel = posixpath.relpath(part, project)
        top = posixpath.dirname(rel)
        if not top or _sensitive(part, project) or any(c in project + top for c in "*?[]()!\\"):
            return None
        # Two levels keeps a rule about one area of the code, not the whole tree.
        area = "/".join(top.split("/")[:2])
        return Rule(tool, f"/{project.rstrip('/')}/{area}/**"), "pattern"
    return None


def _program(word: str) -> str:
    """``/usr/bin/python3.11`` -> ``python``."""
    name = word.rsplit("/", 1)[-1]
    return re.sub(r"[-.\d]+$", "", name) or name


def _proposable(part: str) -> bool:
    toks = shell.tokens(part)
    # Expansions can turn into any command or argument.
    if not toks or _expands(part) or not _PLAIN_NAME.match(toks[0]):
        return False
    name, args = _program(toks[0]), toks[1:]
    if name in _NEVER or name in _RUNNERS or _SHELL.match(name) or name.startswith("mkfs"):
        return False
    if args and args[0] in _DESTRUCTIVE or "publish" in args:
        return False
    if name in _NESTED_VERBS and any(
        a in _DESTRUCTIVE or a == "rm" or a.startswith(("delete-", "terminate-")) for a in args[:4]
    ):
        return False
    if (
        args
        and args[0] in _RUN_WORDS
        and any(a.rsplit("/", 1)[-1] in ("rm", "rimraf", "sudo", "sh", "bash") for a in args)
    ):
        return False
    if any(a.startswith(("/dev/stdin", "/dev/fd", "/proc/")) for a in args):
        return False
    # Reads its program from a pipe.
    if name in _EXACT_ONLY and args[-1:] == ["-"] or name in ("psql", "mysql", "sqlite") and not args:
        return False
    if name in _INTERPRETERS:
        # Without a script it runs whatever is piped into it.
        if args and args[0] in ("-u", "-B", "-O", "--test"):
            return args[0] == "--test" or (len(args) > 1 and not args[1].startswith("-"))
        return bool(args) and (
            not args[0].startswith("-") or (args[0] in ("-c", "-e", "-m") and len(args) > 1)
        )
    if name == "find" and any(a.startswith(("-exec", "-delete", "-ok", "-fprint")) for a in args):
        return False
    # An option before the subcommand hides it: git -C . clean, kubectl -n prod delete.
    if name in _EXACT_ONLY and name in _HAS_SUBCOMMANDS and args and args[0].startswith("-"):
        return args[0] in ("--version", "--help")
    if name == "git" and args:
        if any(_GIT_FORCE.match(a) for a in args) or (args[0] == "stash" and {"drop", "clear"} & set(args)):
            return False
        if args[0] == "push":
            return all(a in ("-u", "--set-upstream") or _PLAIN_REF.match(a) for a in args[1:])
        if args[0] == "checkout" and ("--" in args or "." in args):
            return False
    return True


def _expands(part: str) -> bool:
    """True if the shell could turn ``part`` into other words than it shows."""
    unquoted = re.sub(r"'[^']*'", "", part)
    return "$" in unquoted or bool(re.search(r"[{}]", re.sub(r'"[^"]*"', "", unquoted)))


def _prefix(toks: list[str]) -> tuple[str, str]:
    for n in (3, 2, 1):
        if len(toks) >= n and tuple(toks[:n]) in _WILDCARD_OK:
            return " ".join(toks[:n]), "pattern"
    if len(toks) > 2 and tuple(toks[:2]) in _SCRIPT_RUNNERS and not toks[2].startswith("-"):
        return " ".join(toks[:3]), "pattern"
    if _program(toks[0]) in _EXACT_ONLY:
        if tuple(toks[:2]) == ("git", "commit"):
            return "git commit", "broad"  # it would also allow --no-verify
        return "", ""
    if len(toks) > 1 and toks[1] in _RUN_WORDS:
        return "", ""  # bundle exec, hatch run: runs any command
    if len(toks) > 1 and toks[1].replace("-", "").isalpha() and not toks[1].startswith("-"):
        return " ".join(toks[:2]), "broad"
    return toks[0], "broad"


def _sensitive(path: str, project: str) -> bool:
    root = project.rstrip("/") + "/"
    # The project itself may live in a dot folder; only what is inside it counts.
    parts = (path[len(root) :] if project and path.startswith(root) else path).split("/")
    return any(p.startswith(".") for p in parts) or bool(_SENSITIVE_FILE.match(parts[-1]))


def _ask(refused: list[Call], approved: list[Call]) -> list[Candidate]:
    """Things refused repeatedly and never approved: always ask, in any mode."""
    pool: dict[Rule, Candidate] = {}
    for call in refused:
        found = units(call)
        # In a compound command there is no telling which part was refused.
        if not found or len(found[1]) != 1 or found[0] != "Bash":
            continue
        toks = shell.tokens(found[1][0])
        if not toks or never_prompts(found[1][0]):
            continue
        prefix = " ".join(toks[:2]) if len(toks) > 1 and toks[1].isalpha() else toks[0]
        if any(c in prefix for c in "*()\\$") or not (found[1][0] + " ").startswith(prefix + " "):
            continue
        rule = Rule("Bash", prefix + " *")
        pool.setdefault(rule, Candidate(rule, "ask", "pattern")).calls.append(call)
    out = []
    for cand in pool.values():
        hit = any(
            f and f[0] == "Bash" and any(cand.rule.matches("Bash", p) for p in f[1])
            for f in map(units, approved)
        )
        if len(cand.calls) >= 2 and not hit:
            out.append(cand)
    return out
