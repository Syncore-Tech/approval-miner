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
approval-miner replay            # test the policy, with your edits, on past prompts
approval-miner apply             # show the change to .claude/settings.local.json
approval-miner apply --write     # make it
```

The policy and settings files are read from the directory you are in; `--policy` and
`--settings` change that.

A proposal looks like this:

```
allow Bash(npm test *)   [pattern]
  approved 10x in 2 sessions; expires 2027-01-25
  e.g. Bash: npm test b
  e.g. Bash: npm test a
```

`[narrow]` rules allow one exact thing. `[pattern]` rules have a wildcard in a familiar place,
such as `npm test *`; that says the program is well known, not that every option is harmless.
`[broad]` rules have a wildcard on a program the tool knows nothing
about, or allow an MCP tool with any arguments. Look at those twice.

**Expiry.** Claude Code rules have no end date, so `apply --write` enforces it: it adds
accepted rules and removes the ones it added that have expired. Nothing expires until you run
it, so put it in cron or run it when you start work. It notes which rules are its own in
`.claude/settings.local.approval-miner.json`, and never removes a rule that was in your
settings before. Keep that file and `approval-policy.json` out of git.

**Changing your mind.** If you refuse something an accepted rule could allow, the next
`propose` withdraws that rule, and `apply --write` takes it out of your settings.

**Codex.** `approval-miner apply --codex-rules ~/.codex/rules/my-project.rules --write` writes a
separate rules file, one per project. These rules apply to **every** project on your machine,
and an allowed command runs outside the sandbox. Codex matches command prefixes only, so exact
rules are skipped rather than silently widened.

## How rules are chosen

- A rule needs 3 approvals in 2 different sessions (`--min-count`, `--min-sessions`).
- If you only ever approved one form of a command, you get that exact command. A wildcard
  needs at least two forms.
- A refusal beats any number of approvals. Proposed rules, together with the ones you already
  accepted here, are checked against every refusal in the period you look at (`--days`). When it
  is not certain that a refused command would still prompt, every rule that might match part of it
  is dropped. Refusing `npm test && ./deploy.sh` can therefore cost you `npm test *`.
  Rules you wrote in your settings yourself are not part of this check.
- Commands whose arguments decide what they do (`git push`, `python`, `curl`, `docker run`,
  `npm install`) only get exact rules.
- `rm`, `sudo`, `ssh`, shells, force pushes, `publish`, `delete` and similar are not proposed,
  nor is anything behind a wrapper such as `nice` or `env`. `bundle exec`, `hatch run` and similar
  only get exact rules. This is a list of known names, so it
  cannot be complete. Read each rule before you accept it.
- File rules cover an area such as `src/api/**`. Dotfiles, keys, credentials, `Jenkinsfile`,
  `CLAUDE.md` and similar files are not proposed.
- Commands with substitutions, redirects to files, loops or heredocs are ignored: they are
  neither evidence nor counted as covered.
- Something you refused at least twice and never approved becomes an `ask` rule.

## What the logs can and cannot tell

- **Claude Code** stores who decided each call, so only prompts a person answered count.
  Calls allowed by a mode, a rule or a classifier are not evidence. Checked against version
  2.1.358. Logs without that field cannot show approvals; `scan` lists those calls as "not
  recorded".
- **Codex** stores refusals but not approvals. An approval is inferred when a command asked to
  leave the sandbox, you were the reviewer, and it really ran. A command one of your Codex rules
  already allowed looks the same. Inferred counts are labelled. Checked against version 0.180.0.
  Compressed (`.jsonl.zst`) sessions are not read.
- Neither log format is a documented interface, and either may change.

## Limits

Permission rules are a convenience, not a security boundary. `Bash(npm test *)` runs whatever
your test script says, and an exact rule for `python build.py` still applies after `build.py`
changes. An `Edit(//…/src/**)` rule also covers a sensitive file that later appears there, so
keep `deny` rules for those. If you
delete a rule by hand and add the same one back before the next `apply`, it still counts as ours. Use a sandbox for code you do not trust.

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
