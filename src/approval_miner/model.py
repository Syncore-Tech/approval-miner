from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

# How a tool call was decided.
APPROVED = "approved"  # a person answered the prompt with "yes, once"
ALWAYS = "always"  # allowed by an earlier "don't ask again"; nobody was prompted
REFUSED = "refused"  # a person answered "no"
AUTO = "auto"  # a rule, a mode or a classifier decided; nobody was asked
UNKNOWN = "unknown"  # the log does not say


@dataclass(frozen=True)
class Call:
    id: str
    agent: str  # "claude" or "codex"
    session: str
    time: datetime
    cwd: str
    tool: str
    input: dict = field(hash=False)
    decision: str
    reason: str = ""  # what the person typed when refusing
    inferred: bool = False  # the decision was deduced, not recorded

    @property
    def prompted(self) -> bool:
        return self.decision in (APPROVED, REFUSED)

    def summary(self) -> str:
        i = self.input
        text = i.get("command") or i.get("file_path") or i.get("notebook_path") or i.get("url") or ""
        return redact(f"{self.tool}: {text}" if text else self.tool)


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


_SECRET = re.compile(
    r"""(?ix)
    \b(?:sk|pk|rk)[-_][a-z0-9_-]{16,}
  | \bgh[pousr]_[a-z0-9]{20,} | \bgithub_pat_\w{20,}
  | \bxox[a-z]-[\w-]{10,}
  | \bAKIA[0-9A-Z]{16}\b
  | \beyJ[\w-]{10,}\.[\w-]{10,}(?:\.[\w-]+)?
  | (?:bearer|basic)\s+[a-z0-9._~+/=-]{12,}
  | (?:api[-_]?key|token|secret|passw(?:or)?d|pwd)["']?\s*[=:\s]\s*["']?[^\s"']{6,}
  | (?<=://)[^\s/:@]+:[^\s/@]+(?=@)
    """
)


def has_secret(text: str) -> bool:
    return bool(_SECRET.search(text))


def redact(text: str) -> str:
    return _SECRET.sub("[redacted]", text)
