# approval-miner

Coding agents ask for permission a lot, and you give the same answers again and again.
`approval-miner` reads the answers you already gave in Claude Code and Codex and turns them
into a short list of permission rules. Each rule is scoped, shows its evidence, and expires.
You accept, edit or reject every one.

It runs locally, makes no network requests, uses no model, and has no dependencies.

## Install

Needs Python 3.11 or later.

```bash
pip install git+https://github.com/Syncore-Tech/approval-miner
```

## Use

Run these inside a project you use an agent in:

```bash
approval-miner scan              # how were past calls decided?
approval-miner propose           # write proposed rules to approval-policy.json
approval-miner review            # accept, edit or reject each one
approval-miner backtest          # learn from older prompts, test on newer ones
approval-miner apply             # show the change to .claude/settings.local.json
approval-miner apply --write     # make it
```

A proposal looks like this:

```
allow Bash(npm test *)   [pattern]
  approved 10x in 2 sessions; expires 2027-01-25
  e.g. Bash: npm test b
  e.g. Bash: npm test a
```

`[narrow]` rules allow one exact thing. `[pattern]` rules have a wildcard in a familiar place,
such as `npm test *`. `[broad]` rules have a wildcard on a program the tool knows nothing
about, or allow an MCP tool with any arguments. Look at those twice.

**Expiry.** Claude Code rules have no end date, so `apply --write` enforces it: it adds
accepted rules and removes the ones it added that have expired. Nothing expires until you run
it, so put it in cron or run it when you start work. It never removes a rule that was in your
settings before.

**Codex.** `approval-miner apply --codex-rules ~/.codex/rules/approval-miner.rules --write`
writes a separate rules file. Codex matches command prefixes only, so exact rules are skipped
rather than silently widened. An allowed command in Codex runs outside the sandbox.

## How rules are chosen

- A rule needs 3 approvals in 2 different sessions (`--min-count`, `--min-sessions`).
- If you only ever approved one form of a command, you get that exact command. A wildcard
  needs at least two forms.
- A refusal beats any number of approvals. The proposed rules, alone or combined, never allow
  a call you refused.
- Commands whose arguments decide what they do (`git push`, `python`, `curl`, `docker run`,
  `npm install`) only get exact rules. `rm`, `sudo`, `ssh`, shells, force pushes and similar
  are never proposed.
- File rules cover an area such as `src/api/**`. Files in `.git`, `.github`, `.claude`, `.env`
  and similar are never proposed.
- Commands with substitutions, redirects to files, loops or heredocs are ignored: they are
  neither evidence nor counted as covered.
- Something you refused at least twice and never approved becomes an `ask` rule.

## What the logs can and cannot tell

- **Claude Code** stores who decided each call, so only prompts a person answered count.
  Calls allowed by a mode, a rule or a classifier are not evidence. Approvals were
  checked against a real log from version 2.1.358; the refusal format was taken from that
  version's program text and has not yet been checked against a real refusal. Logs without that field cannot show approvals; `scan` lists those
  calls as "not recorded".
- **Codex** stores refusals but not approvals. An approval is inferred when a command asked to
  leave the sandbox, you were the reviewer, and it was not rejected. A command one of your
  Codex rules already allowed looks the same. Inferred counts are labelled. Compressed
  (`.jsonl.zst`) sessions are not read.
- Neither log format is a documented interface, and either may change.

## Limits

Permission rules are a convenience, not a security boundary. `Bash(npm test *)` runs whatever
your test script says, and an exact rule for `python build.py` still applies after `build.py`
changes. An `Edit(//…/src/**)` rule also covers a sensitive file that later appears there, so
keep `deny` rules for those. Use a sandbox for code you do not trust.

`replay` predicts prompts with its own small matcher, which is meant to be stricter than
Claude Code's. Treat its numbers as estimates.

`approval-policy.json` holds examples of your commands and local paths. Obvious secrets are
redacted, but read it before sharing it.

## Background

Katelyn Lesse's
[The new set of problems for engineers to solve](https://katelynlesse.com/blog/new-problems-for-engineers-to-solve)
asks how a person can meaningfully approve what agents do over long stretches of work. This is
one small answer. It is not affiliated with the author, Anthropic or OpenAI.

## Development

```bash
pip install -e . pytest ruff
pytest && ruff check . && ruff format --check .
```

MIT licensed.
