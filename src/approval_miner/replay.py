"""Run past prompts through a set of rules to see which ones would vanish."""

from __future__ import annotations

from dataclasses import dataclass, field

from .model import REFUSED, Call
from .rules import Rule, cover, may_allow


@dataclass
class Report:
    prompts: int = 0
    skipped: int = 0
    # Refused by a person, yet these rules could have let it run.
    wrongly_allowed: list[Call] = field(default_factory=list)
    used: dict[Rule, int] = field(default_factory=dict)

    @property
    def share(self) -> float:
        return self.skipped / self.prompts if self.prompts else 0.0


def replay(calls: list[Call], allow: list[Rule]) -> Report:
    report = Report(used={r: 0 for r in allow})
    for call in calls:
        if not call.prompted:
            continue
        report.prompts += 1
        if call.decision == REFUSED:
            if may_allow(call, allow):
                report.wrongly_allowed.append(call)
            continue
        used = cover(call, allow)
        if used is None:
            continue
        report.skipped += 1
        for rule in used:
            report.used[rule] += 1
    return report


def split_by_time(calls: list[Call], holdout: float) -> tuple[list[Call], list[Call]]:
    """Older prompts to learn from, newer ones to test on."""
    prompts = sorted((c for c in calls if c.prompted), key=lambda c: c.time)
    cut = round(len(prompts) * (1 - holdout))
    return prompts[:cut], prompts[cut:]
