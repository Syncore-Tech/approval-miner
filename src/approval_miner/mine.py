"""Find rules worth proposing in a history of approvals and refusals."""

from __future__ import annotations

import posixpath
from collections import defaultdict
from dataclasses import dataclass, field

from . import shell
from .model import APPROVED, REFUSED, Call, has_secret
from .rules import Rule, cover, never_prompts, units

# Never proposed, however often they were approved.
_NEVER = frozenset(
    """rm rmdir shred dd mkfs sudo su doas eval exec source . xargs env kill pkill killall
    shutdown reboot chmod chown bash sh zsh dash fish ksh ssh crontab launchctl
    systemctl security""".split()
)
_NEVER_ARGS = {
    ("git", "clean"),
    ("git", "filter-branch"),
    ("git", "config"),
    ("npm", "publish"),
    ("terraform", "apply"),
    ("terraform", "destroy"),
    ("kubectl", "delete"),
}
_FORCE = {"--force", "-f", "--force-with-lease", "--hard", "--no-verify", "--delete", "--mirror"}

# Only these get a wildcard without a "broad" label. The key is the literal prefix.
_WILDCARD_OK = {
    tuple(p.split())
    for p in """git add|git commit|git status|git log|git diff|git show|git blame|git switch
    |npm test|pnpm test|yarn test|cargo build|cargo test|cargo check|cargo clippy|cargo fmt
    |go build|go test|go vet|docker ps|docker images|docker logs|docker inspect
    |docker compose ps|docker compose logs|kubectl get|kubectl describe|kubectl logs
    |gh pr view|gh pr list|gh pr diff|gh pr checks|gh issue view|gh issue list|gh run view
    |gh run list|pytest|python -m pytest|python3 -m pytest|uv run pytest|ruff check|ruff format
    |mypy|tsc|eslint|prettier|black|jest|vitest|mkdir|touch|terraform fmt|terraform validate""".split("|")
}
_SCRIPT_RUNNERS = {("npm", "run"), ("pnpm", "run"), ("yarn", "run"), ("bun", "run")}
# The arguments decide what these do, so a wildcard would allow almost anything.
_EXACT_ONLY = frozenset(
    """git npm pnpm yarn bun npx bunx pip pip3 uv uvx poetry cargo go docker podman kubectl helm
    gh glab aws gcloud az terraform make just python python3 node deno ruby perl php lua osascript
    curl wget scp rsync nc find sed awk tee mv cp ln tar unzip open brew apt apt-get psql mysql
    sqlite3 direnv devbox mise watch setsid flock ionice nice stdbuf command builtin""".split()
)
_SENSITIVE_PARTS = frozenset(".git .claude .codex .ssh .aws .gnupg .github .husky .vscode .idea".split())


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


def mine(calls: list[Call], project: str = "", min_count: int = 3, min_sessions: int = 2) -> Result:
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
            for pool, made in ((exact, _exact(tool, part)), (wide, _wide(tool, part, project))):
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

    # Rules can be fine alone and still add up to something that was refused.
    for call in refused:
        while used := cover(call, [c.rule for c in chosen]):
            weakest = min((c for c in chosen if c.rule in used), key=lambda c: len(c.calls))
            chosen.remove(weakest)
            vetoed.append((weakest.rule, call))

    chosen += _ask(refused, approved)
    chosen.sort(key=lambda c: (c.effect, -len(c.calls), str(c.rule)))
    return Result(chosen, vetoed)


def _refused_by_itself(rule: Rule, refused: list[Call]) -> Call | None:
    for call in refused:
        found = units(call)
        if not found:
            continue
        tool, parts = found
        if tool == "Bash":
            parts = [p for p in parts if not never_prompts(p)] or parts
        if parts and all(rule.matches(tool, p) for p in parts):
            return call
    return None


def _exact(tool: str, part: str) -> tuple[Rule, str] | None:
    if tool == "Bash":
        # "*" is always a wildcard in a rule and brackets end one, so a command
        # that contains them cannot be written down exactly.
        if never_prompts(part) or len(part) > 200 or any(c in part for c in "*()\\\n"):
            return None
        if has_secret(part) or not _proposable(shell.tokens(part)):
            return None
        return Rule("Bash", part), "narrow"
    if tool in ("Edit", "Read"):
        if _sensitive(part) or any(c in part for c in "*?[]()!\\"):
            return None
        return Rule(tool, "/" + part), "narrow"
    if tool.startswith("mcp__"):
        return Rule(tool), "broad"  # every argument is allowed
    return Rule(tool, part), "narrow"


def _wide(tool: str, part: str, project: str) -> tuple[Rule, str] | None:
    if tool == "Bash":
        toks = shell.tokens(part)
        if never_prompts(part) or not _proposable(toks):
            return None
        prefix, risk = _prefix(toks)
        # The rule is matched against the raw text, so quoting must not hide in it.
        if not prefix or not (part + " ").startswith(prefix + " ") or any(c in prefix for c in "*()\\$"):
            return None
        return Rule("Bash", prefix + " *"), risk
    if tool in ("Edit", "Read") and project and part.startswith(project.rstrip("/") + "/"):
        rel = posixpath.relpath(part, project)
        top = posixpath.dirname(rel)
        if not top or _sensitive(part) or any(c in top for c in "*?[]()!\\"):
            return None
        # Two levels keeps a rule about one area of the code, not the whole tree.
        area = "/".join(top.split("/")[:2])
        return Rule(tool, f"/{project.rstrip('/')}/{area}/**"), "pattern"
    return None


def _proposable(toks: list[str]) -> bool:
    if not toks:
        return False
    name = toks[0].rsplit("/", 1)[-1]
    if name in _NEVER or tuple(toks[:2]) in _NEVER_ARGS:
        return False
    if name in ("python", "python3", "node", "ruby", "perl", "php") and (len(toks) == 1 or toks[1] == "-"):
        return False  # runs whatever is piped into it
    if name == "find" and any(t in ("-exec", "-execdir", "-delete", "-ok") for t in toks):
        return False
    return not (name == "git" and _FORCE & set(toks))


def _prefix(toks: list[str]) -> tuple[str, str]:
    for n in (3, 2, 1):
        if len(toks) >= n and tuple(toks[:n]) in _WILDCARD_OK:
            return " ".join(toks[:n]), "pattern"
    if len(toks) > 2 and tuple(toks[:2]) in _SCRIPT_RUNNERS and not toks[2].startswith("-"):
        return " ".join(toks[:3]), "pattern"
    if toks[0].rsplit("/", 1)[-1] in _EXACT_ONLY:
        return "", ""
    if len(toks) > 1 and toks[1].replace("-", "").isalpha() and not toks[1].startswith("-"):
        return " ".join(toks[:2]), "broad"
    return toks[0], "broad"


def _sensitive(path: str) -> bool:
    parts = path.split("/")
    return bool(_SENSITIVE_PARTS & set(parts)) or parts[-1].startswith((".env", ".bash", ".zsh", ".npmrc"))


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
