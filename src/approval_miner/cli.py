"""Turn past agent approvals and refusals into scoped, expiring permission rules."""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import __version__, claude_log, codex_log, policy
from .apply import CODEX_HEADER, codex_rules, ledger_path, plan, read_ledger, read_settings
from .mine import mine
from .model import ALWAYS, APPROVED, AUTO, REFUSED, UNKNOWN, Call, redact
from .replay import replay, split_by_time
from .rules import Rule


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return args.run(args)
    except (ValueError, OSError, KeyError) as e:
        print(f"approval-miner: {e}", file=sys.stderr)
        return 2
    except (KeyboardInterrupt, EOFError):
        print("\nstopped", file=sys.stderr)
        return 130


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="approval-miner", description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(required=True, metavar="COMMAND")

    logs = argparse.ArgumentParser(add_help=False)
    logs.add_argument("--project", default=".", help="only calls made in this directory (default: here)")
    logs.add_argument("--all-projects", action="store_true", help="use calls from every directory")
    logs.add_argument("--days", type=int, default=90, help="how far back to look (default: 90)")
    logs.add_argument("--claude-logs", type=Path, help="default: ~/.claude/projects")
    logs.add_argument("--codex-logs", type=Path, help="default: ~/.codex/sessions")

    thresholds = argparse.ArgumentParser(add_help=False)
    thresholds.add_argument("--min-count", type=int, default=3, help="approvals needed (default: 3)")
    thresholds.add_argument("--min-sessions", type=int, default=2, help="sessions needed (default: 2)")

    file = argparse.ArgumentParser(add_help=False)
    file.add_argument("--policy", type=Path, default=Path("approval-policy.json"))

    c = sub.add_parser("scan", parents=[logs], help="count how past calls were decided")
    c.set_defaults(run=_scan)
    c = sub.add_parser("propose", parents=[logs, thresholds, file], help="write proposed rules")
    c.add_argument("--ttl", type=int, default=30, metavar="DAYS", help="rule lifetime (default: 30)")
    c.set_defaults(run=_propose)
    c = sub.add_parser("review", parents=[file], help="accept, edit or reject each proposed rule")
    c.set_defaults(run=_review)
    c = sub.add_parser("replay", parents=[logs, file], help="test the policy against past prompts")
    c.add_argument("--accepted", action="store_true", help="only accepted rules, not proposed ones")
    c.set_defaults(run=_replay)
    c = sub.add_parser("backtest", parents=[logs, thresholds], help="learn from old prompts, test on new")
    c.add_argument("--holdout", type=float, default=0.3, help="newest share to test on (default: 0.3)")
    c.set_defaults(run=_backtest)
    c = sub.add_parser("apply", parents=[file], help="sync accepted rules to settings, drop expired")
    c.add_argument("--settings", type=Path, default=Path(".claude/settings.local.json"))
    c.add_argument("--codex-rules", type=Path, help="write this Codex .rules file instead")
    c.add_argument("--write", action="store_true", help="make the change (default: only show it)")
    c.set_defaults(run=_apply)
    return p


def _now() -> datetime:
    return datetime.now(UTC)


def _load(args: argparse.Namespace) -> list[Call]:
    home = Path.home()
    claude = args.claude_logs or Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude") / "projects"
    codex = args.codex_logs or Path(os.environ.get("CODEX_HOME") or home / ".codex") / "sessions"
    for given in (args.claude_logs, args.codex_logs):
        if given and not given.exists():
            raise ValueError(f"no such path: {given}")
    since = _now() - timedelta(days=args.days)
    project = str(Path(args.project).resolve())
    seen: dict[tuple[str, str], Call] = {}
    for reader, root in ((claude_log.read, claude), (codex_log.read, codex)):
        if not root.exists():
            continue
        for call in reader(root):
            inside = call.cwd == project or call.cwd.startswith(project.rstrip("/") + "/")
            if call.time >= since and (args.all_projects or inside):
                # Resumed and forked sessions repeat earlier calls.
                seen.setdefault((call.agent, call.id), call)
    return sorted(seen.values(), key=lambda c: c.time)


def _project(args: argparse.Namespace) -> str:
    return "" if args.all_projects else str(Path(args.project).resolve())


def _scan(args: argparse.Namespace) -> int:
    calls = _load(args)
    labels = {
        APPROVED: "approved at a prompt",
        REFUSED: "refused at a prompt",
        ALWAYS: 'allowed by "don\'t ask again"',
        AUTO: "decided without asking",
        UNKNOWN: "not recorded in the log",
    }
    print(f"{len(calls)} tool calls in the last {args.days} days")
    for agent in ("claude", "codex"):
        counts = Counter(c.decision for c in calls if c.agent == agent)
        if counts:
            print(f"\n{agent}")
            for key, label in labels.items():
                print(f"  {counts[key]:6}  {label}")
    if any(c.inferred for c in calls):
        print("\nCodex does not record approvals; those counts are inferred.")
    refusals = [c for c in calls if c.decision == REFUSED and c.reason]
    if refusals:
        print("\nWhat you said when refusing:")
        for c in refusals[-10:]:
            print(f"  {_line(c.summary(), 70)}\n      {_line(redact(c.reason), 90)}")
    return 0


def _propose(args: argparse.Namespace) -> int:
    calls, now = _load(args), _now()
    old = policy.load(args.policy) if args.policy.exists() else None
    existing: tuple[Rule, ...] = ()
    if old:
        for r, call in policy.contradicted(old, calls, now):
            r["status"] = "proposed"
            old["withdrawn"] = [*{*old.get("withdrawn", []), r["rule"]}]
            print(f"no longer accepted: {r['rule']}\n  you later refused: {_line(call.summary(), 90)}")
            print("  Run `apply --write` to take it out of your settings.\n")
        existing = tuple(Rule.parse(r) for r in policy.active(old, now, "allow"))
    result = mine(calls, _project(args), args.min_count, args.min_sessions, existing)
    allow = [c.rule for c in result.candidates if c.effect == "allow"]
    report = replay(calls, [*existing, *allow])
    new = {
        "version": policy.VERSION,
        "generated": now.isoformat(timespec="seconds"),
        "project": _project(args) or "*",
        "rules": [policy.entry(c, report, now, args.ttl) for c in result.candidates],
    }
    merged = policy.merge(old, new, now)
    policy.write_json(args.policy, merged)
    waiting = [r for r in merged["rules"] if r["status"] == "proposed"]
    if not waiting:
        print(f"No new rules to propose from {report.prompts} prompts.")
    for r in waiting:
        _show(r)
    for rule, call in result.vetoed:
        print(f"\nnot proposed: {rule}\n  you refused: {_line(call.summary(), 90)}")
    if report.prompts:
        print(
            f"\nAll of these together would have skipped {report.skipped} of {report.prompts} past prompts."
        )
        print("That is measured on the same prompts they came from; `backtest` gives a fairer number.")
    print(f"\nWrote {args.policy}. Nothing is active until you run `review` and `apply --write`.")
    return 0


def _show(r: dict) -> None:
    e = r["evidence"]
    count = f"approved {e['approved']}x" if "approved" in e else f"refused {e['refused']}x"
    note = f", {e['inferred']} inferred" if e["inferred"] else ""
    print(f"\n{r['effect']:5} {r['rule']}   [{r['risk']}]")
    print(f"  {count} in {e['sessions']} sessions{note}; expires {r['expires'][:10]}")
    for text in e["examples"]:
        print(f"  e.g. {_line(text, 90)}")
    for text in e.get("reasons", []):
        print(f"  you said: {_line(redact(text), 90)}")


def _review(args: argparse.Namespace) -> int:
    data = policy.load(args.policy)
    waiting = [r for r in data["rules"] if r["status"] == "proposed"]
    for n, r in enumerate(waiting, 1):
        _show(r)
        while True:
            answer = (
                input(f"({n}/{len(waiting)}) [a]ccept, [e]dit, [r]eject, [s]kip, [q]uit? ").strip().lower()
            )
            if answer == "e":
                text = input("rule: ").strip()
                try:
                    r["rule"] = str(Rule.parse(text))
                except ValueError as e:
                    print(e)
                    continue
                r["edited"] = True
                print(f"now: {r['rule']}")
                continue
            if answer in ("a", "r", "s", "q"):
                break
        if answer == "q":
            break
        if answer != "s":
            r["status"] = "accepted" if answer == "a" else "rejected"
            r["accepted"] = _now().isoformat(timespec="seconds") if answer == "a" else None
            policy.write_json(args.policy, data)  # each verdict survives a later Ctrl-C
    counts = Counter(r["status"] for r in data["rules"])
    print(f"\n{counts['accepted']} accepted, {counts['rejected']} rejected, {counts['proposed']} still open")
    return 0


def _replay(args: argparse.Namespace) -> int:
    data, now = policy.load(args.policy), _now()
    rules = [
        Rule.parse(r["rule"])
        for r in data["rules"]
        if r["effect"] == "allow"
        and not policy.expired(r, now)
        and r["status"] in (("accepted",) if args.accepted else ("accepted", "proposed"))
    ]
    return _print_report(replay(_load(args), rules))


def _backtest(args: argparse.Namespace) -> int:
    if not 0 < args.holdout < 1:
        raise ValueError("--holdout must be between 0 and 1")
    past, future = split_by_time(_load(args), args.holdout)
    if not past or not future:
        print("Not enough prompts to split.")
        return 1
    result = mine(past, _project(args), args.min_count, args.min_sessions)
    allow = [c.rule for c in result.candidates if c.effect == "allow"]
    print(f"Learned {len(allow)} rules from {len(past)} older prompts; testing on {len(future)} newer ones.")
    return _print_report(replay(future, allow))


def _print_report(report) -> int:
    print(f"{report.skipped} of {report.prompts} prompts skipped ({report.share:.0%})")
    for rule, n in sorted(report.used.items(), key=lambda x: -x[1]):
        print(f"  {n:5}  {rule}")
    if report.wrongly_allowed:
        print(f"\nThese rules could have allowed {len(report.wrongly_allowed)} calls you refused:")
        for c in report.wrongly_allowed:
            print(f"  {_line(c.summary(), 100)}")
        return 1
    print("None of the calls you refused would have been allowed.")
    return 0


def _apply(args: argparse.Namespace) -> int:
    data, now = policy.load(args.policy), _now()
    if args.codex_rules:
        text, skipped = codex_rules(data, now)
        print(text, end="")
        for rule in skipped:
            print(f"# skipped, Codex cannot express it: {rule}", file=sys.stderr)
        if args.write:
            if args.codex_rules.exists():
                first = args.codex_rules.read_text(encoding="utf-8").split("\n", 1)[0]
                if first != CODEX_HEADER + data["project"]:
                    raise ValueError(
                        f"{args.codex_rules} holds other rules ({first[:80]}); choose another file"
                    )
            args.codex_rules.parent.mkdir(parents=True, exist_ok=True)
            args.codex_rules.write_text(text, encoding="utf-8")
        return 0
    before = read_ledger(args.settings)
    settings, ledger, changes = plan(data, read_settings(args.settings), before, now)
    print("\n".join(changes) if changes else "Settings already match the policy.")
    if not args.write:
        if changes:
            print(f"\nDry run. Add --write to change {args.settings}.")
        return 0
    # The ledger goes first: if the second write fails, a rule is listed as ours
    # but absent, which is harmless. The reverse would leave one that never expires.
    if ledger != before:
        policy.write_json(ledger_path(args.settings), {"rules": ledger})
    if changes:
        policy.write_json(args.settings, settings)
    return 0


def _line(text: str, width: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1] + "…"
