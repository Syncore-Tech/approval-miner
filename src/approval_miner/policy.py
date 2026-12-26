"""The policy file: proposed rules, a person's verdict on each, and expiry."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from .mine import Candidate
from .model import REFUSED, Call, parse_time
from .replay import Report
from .rules import Rule, may_allow

VERSION = 1
STATUSES = ("proposed", "accepted", "rejected")


def load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise ValueError(f"{path} is not a version {VERSION} policy file")
    for r in data["rules"]:
        Rule.parse(r["rule"])
        if r["status"] not in STATUSES or r["effect"] not in ("allow", "ask"):
            raise ValueError(f"{path}: bad status or effect on {r['rule']}")
        if parse_time(r["expires"]) is None:
            raise ValueError(f"{path}: {r['rule']} needs an expiry date")
    return data


def write_json(path: Path, data: dict) -> None:
    """Replace ``path`` in one step, so a crash cannot leave half a file."""
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def entry(cand: Candidate, report: Report, now: datetime, ttl_days: int) -> dict:
    calls = sorted(cand.calls, key=lambda c: c.time)
    out = {
        "rule": str(cand.rule),
        "effect": cand.effect,
        "status": "proposed",
        "risk": cand.risk,
        "expires": (now + timedelta(days=ttl_days)).isoformat(timespec="seconds"),
        "evidence": {
            "approved" if cand.effect == "allow" else "refused": len(calls),
            "sessions": cand.sessions,
            "first": calls[0].time.isoformat(timespec="seconds"),
            "last": calls[-1].time.isoformat(timespec="seconds"),
            "inferred": sum(c.inferred for c in calls),
            "examples": list(dict.fromkeys(c.summary()[:160] for c in reversed(calls)))[:3],
        },
    }
    if cand.effect == "allow":
        out["prompts_it_helps_skip"] = report.used.get(cand.rule, 0)
    else:
        out["evidence"]["reasons"] = list(dict.fromkeys(c.reason[:200] for c in calls if c.reason))[:3]
    return out


def contradicted(policy: dict, calls: list[Call], now: datetime) -> list[tuple[dict, Call]]:
    """Accepted rules that could allow something refused after they were accepted."""
    rules = [
        r
        for r in policy["rules"]
        if r["status"] == "accepted" and r["effect"] == "allow" and not expired(r, now)
    ]
    out: list[tuple[dict, Call]] = []
    for call in calls:
        if call.decision != REFUSED:
            continue
        used = may_allow(call, [Rule.parse(r["rule"]) for r in rules])
        for r in rules:
            since = parse_time(r.get("accepted"))
            if Rule.parse(r["rule"]) in used and (since is None or call.time > since):
                if all(r is not seen for seen, _ in out):
                    out.append((r, call))
    return out


def merge(old: dict | None, new: dict, now: datetime) -> dict:
    """Keep every verdict a person already gave; an expired one is asked again."""
    if old is None:
        return new
    kept = {
        (r["effect"], r["rule"]): r
        for r in old["rules"]
        if r["status"] == "rejected" or (r["status"] == "accepted" and not expired(r, now))
    }
    fresh = [r for r in new["rules"] if (r["effect"], r["rule"]) not in kept]
    return {**new, "rules": list(kept.values()) + fresh, "withdrawn": old.get("withdrawn", [])}


def expired(rule: dict, now: datetime) -> bool:
    return parse_time(rule["expires"]) <= now


def active(policy: dict, now: datetime, effect: str) -> list[str]:
    return [
        r["rule"]
        for r in policy["rules"]
        if r["status"] == "accepted" and r["effect"] == effect and not expired(r, now)
    ]
