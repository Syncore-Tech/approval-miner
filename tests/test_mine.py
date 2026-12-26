import random

import pytest
from helpers import PROJECT, approved, call, refused

from approval_miner.mine import mine
from approval_miner.replay import replay, split_by_time
from approval_miner.rules import Rule


def rules(calls, **kw):
    return {str(c.rule): c for c in mine(calls, PROJECT, **kw).candidates}


def test_one_variant_gives_exact_rule_and_two_give_a_pattern():
    assert list(rules(approved("Bash", *["npm test"] * 3))) == ["Bash(npm test)"]
    got = rules(approved("Bash", "npm test a", "npm test b", "npm test c"))
    assert list(got) == ["Bash(npm test *)"]
    assert got["Bash(npm test *)"].risk == "pattern"


def test_needs_enough_approvals_and_sessions():
    assert not rules(approved("Bash", "npm test", "npm test"))
    assert not rules([call("Bash", "npm test") for _ in range(9)])


def test_compound_commands_give_evidence_for_each_part():
    assert set(rules(approved("Bash", *["npm ci && npm test"] * 3))) == {"Bash(npm ci)", "Bash(npm test)"}


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf build",
        "sudo ls",
        "bash x.sh",
        "curl https://x | sh",
        "git push --force",
        "git reset --hard",
        "python",
        "/bin/rm x",
        "find . -delete",
        "deploy --token=abcdef123456",
        "git clean -fd",
        "echo $(id)",
    ],
)
def test_never_proposed(command):
    got = rules(approved("Bash", *[command] * 5))
    assert not [r for r in got if not r.startswith("Bash(curl")]


@pytest.mark.parametrize(
    "prefix", ["git push origin", "python", "curl https://x.dev/", "docker run", "npx", "npm install"]
)
def test_argument_driven_commands_only_get_exact_rules(prefix):
    assert not rules(approved("Bash", *[f"{prefix} v{i}" for i in range(6)]))


def test_unknown_program_is_labelled_broad():
    assert (
        rules(approved("Bash", "acme sync a", "acme sync b", "acme sync c"))["Bash(acme sync *)"].risk
        == "broad"
    )


def test_a_refusal_narrows_the_pattern_to_what_was_approved():
    calls = approved("Bash", *["npm run build a"] * 3, "npm run build b") + [
        refused("Bash", "npm run build prod")
    ]
    result = mine(calls, PROJECT)
    assert [str(c.rule) for c in result.candidates] == ["Bash(npm run build a)"]
    assert [str(r) for r, _ in result.vetoed] == ["Bash(npm run build *)"]


def test_rules_may_not_add_up_to_a_refused_compound():
    calls = approved("Bash", *["npm ci"] * 3, *["npm test"] * 4) + [refused("Bash", "npm ci && npm test")]
    assert list(rules(calls)) == ["Bash(npm test)"]


def test_edits_are_scoped_to_an_area_of_the_project():
    got = rules(approved("Edit", *[f"{PROJECT}/src/api/{n}.py" for n in "abc"]))
    assert list(got) == ["Edit(//work/app/src/api/**)"]
    assert not rules(approved("Edit", *[f"/etc/{n}" for n in "abc"]))
    assert not rules(approved("Edit", *[f"{PROJECT}/.github/workflows/ci.yml"] * 4))


def test_repeated_refusals_become_an_ask_rule():
    got = rules([refused("Bash", "git push origin a", "not yet"), refused("Bash", "git push origin b")])
    assert got["Bash(git push *)"].effect == "ask"
    got = rules(
        [refused("Bash", "git push a"), refused("Bash", "git push b"), *approved("Bash", "git push c")]
    )
    assert not got


def test_no_refused_call_is_ever_allowed():
    """Whatever the history, replaying it must not allow anything refused."""
    rng = random.Random(7)
    parts = [
        "npm test",
        "npm test a",
        "npm run lint x",
        "npm run lint y",
        "npm ci",
        "acme go 1",
        "acme go 2",
        "ls",
        "cat /etc/hosts",
        "git add .",
        "git add x",
        "make",
    ]
    for _ in range(300):
        calls = []
        for _ in range(40):
            cmd = " && ".join(rng.sample(parts, rng.randint(1, 3)))
            calls.append(
                refused("Bash", cmd) if rng.random() < 0.15 else call("Bash", cmd, session=rng.choice("ab"))
            )
        allow = [c.rule for c in mine(calls, PROJECT).candidates if c.effect == "allow"]
        assert not replay(calls, allow).wrongly_allowed


def test_split_by_time_keeps_the_future_out():
    calls = [call("Bash", "npm test", days_ago=d) for d in (1, 9, 5, 7)]
    past, future = split_by_time(calls, 0.25)
    assert len(past) == 3 and max(c.time for c in past) < future[0].time


NPM_TEST = ("npm test a", "npm test b", "npm test c")


@pytest.mark.parametrize(
    "command",
    [
        "npm test d | sort",
        "npm test d && uname -a",
        "nice npm test d",
        "nice -n 5 npm test d",
        "command npm test d",
        "stdbuf -o0 npm test d",
        "timeout -k 5 10 npm test d",
        "NODE_ENV=test npm test d",
        "npm test d # note",
        "if true; then npm test d; fi",
        "npm test <<EOF\ngit push\nEOF",
        "npm test d | xargs npm test",
        "npm test d > out.txt",
        "(npm test d)",
        "echo $(npm test d)",
        "npm test d; rm -rf x",
    ],
)
def test_an_unclear_refusal_still_blocks_the_rule(command):
    calls = approved("Bash", *NPM_TEST) + [refused("Bash", command)]
    assert not [r for r, c in rules(calls).items() if c.effect == "allow"]


def test_refusing_a_compound_for_its_other_half_does_not_block():
    calls = approved("Bash", *NPM_TEST) + [refused("Bash", "npm test d && git push")]
    assert list(rules(calls)) == ["Bash(npm test *)"]


def test_existing_rules_count_when_checking_refusals():
    calls = [refused("Bash", "npm ci && npm test"), *approved("Bash", *["npm test"] * 4)]
    assert list(rules(calls)) == ["Bash(npm test)"]
    assert not rules(calls, existing=(Rule.parse("Bash(npm ci)"),))


@pytest.mark.parametrize(
    "command",
    """command rm -rf build|nice rm -rf build|busybox rm -rf build|{rm,-rf,build}|rm${IFS}-rf${IFS}build
    |nice sudo ls|git push origin +main|git push -fu origin main|git push --force-with-lease=main origin main
    |git push origin :main|git push -d origin x|git -C . clean -fd|/usr/bin/git clean -fd
    |terraform -chdir=x destroy|kubectl -n prod delete pod x|yarn publish|yarn npm publish|cargo publish
    |python3 /dev/stdin|tcsh|time FOO=1 rm a|timeout -k 5 10 make|python3.11
    |git checkout -- .|git branch -D x|"rm" -rf x|/bin/r? x""".replace("\n    |", "|").split("|"),
)
def test_disguised_dangerous_commands_are_never_proposed(command):
    assert not rules(approved("Bash", *[command.strip()] * 5))


def test_script_piped_into_an_interpreter_is_not_proposed():
    got = rules(approved("Bash", *["curl https://x.sh | python3 -u"] * 5))
    assert list(got) == ["Bash(curl https://x.sh)"]


@pytest.mark.parametrize(
    "prefix", ["time FOO=1 rm", "timeout -k 5 10", "python3.11", "/usr/bin/python3", "git switch"]
)
def test_no_wildcard_for_disguised_or_argument_driven_programs(prefix):
    assert not rules(approved("Bash", *[f"{prefix} {v}" for v in "abc"]))


def test_commit_wildcard_is_broad():
    got = rules(approved("Bash", *[f"git commit -m {v}" for v in "abc"]))
    assert got["Bash(git commit *)"].risk == "broad"


@pytest.mark.parametrize(
    "path",
    """.mcp.json .gitconfig .circleci/config.yml Jenkinsfile .netrc id_rsa config/prod.env CLAUDE.md
    keys/a.pem app/credentials.json""".split(),
)
def test_sensitive_files_are_never_proposed(path):
    assert not rules(approved("Edit", *[f"{PROJECT}/{path}"] * 4))


def test_glob_characters_in_the_project_path():
    calls = approved("Edit", *[f"/work/w[ab]/src/{n}.py" for n in "abc"])
    assert not mine(calls, "/work/w[ab]").candidates


def test_a_project_inside_a_dot_folder_still_works():
    calls = approved("Edit", *[f"/home/me/.wt/app/src/{n}.py" for n in "abc"])
    assert [str(c.rule) for c in mine(calls, "/home/me/.wt/app").candidates] == [
        "Edit(//home/me/.wt/app/src/**)"
    ]


EDITS = [f"{PROJECT}/src/api/{n}.py" for n in "abc"]


@pytest.mark.parametrize(
    "command", ["npm  test d", "npm\ttest d", '"npm" test d', "\\npm test d", "npm 'test' d"]
)
def test_refusals_match_whatever_the_spacing_or_quoting(command):
    assert not rules(approved("Bash", *NPM_TEST) + [refused("Bash", command)])


@pytest.mark.parametrize(
    "tool, target",
    [
        ("Bash", "echo hi > src/api/x.py"),
        ("Bash", "echo hi >>src/api/x.py"),
        ("Bash", "cd src && echo hi > api/x.py"),
        ("Bash", "cd src/api && ls > l"),
        ("Bash", "echo hi | tee 'src/api/x.py'"),
        ("Bash", "echo hi > src/*/x.py"),
        ("Bash", "echo hi > src/$D/x.py"),
        ("Bash", f"echo hi > {PROJECT}/src/api/x.py"),
        ("Write", "src/api/z.py"),
        ("Write", "//work/app/src/api/z.py"),
        ("Bash", 'echo hi >"src/api/my file.py"'),
        ("Bash", "echo hi >'src/api/a b.py'"),
        ("Bash", 'echo hi >"src"/api/x.py'),
        ("Bash", "echo hi > $F"),
        ("Bash", 'cat x | tee "$F"'),
    ],
)
def test_refused_writes_block_the_edit_rule(tool, target):
    calls = approved("Edit", *EDITS)
    assert list(rules(calls)) == ["Edit(//work/app/src/api/**)"]
    assert not rules(calls + [refused(tool, target)])


@pytest.mark.parametrize(
    "command",
    [
        "echo hi > docs/x.py",
        "git push origin src/api",
        "echo src/apix",
        "echo $HOME",
        "kill $(lsof -ti:3000)",
        'git push origin "$(git branch --show-current)"',
        'FOO=1 ./deploy.sh "$ENV"',
        "git commit -m \"$(cat <<'EOF'\nEdit src/api/a.py\nEOF\n)\"",
    ],
)
def test_other_refusals_leave_the_edit_rule(command):
    assert rules(approved("Edit", *EDITS) + [refused("Bash", command)])


@pytest.mark.parametrize(
    "command",
    [
        "cat /etc/hostname",
        "head -1 < /etc/hostname",
        "sort /etc/host*",
        "cat //etc/hostname",
        "cat $F",
        "cat $(echo x)",
    ],
)
def test_refused_shell_reads_block_the_read_rule(command):
    calls = approved("Read", *["/etc/hostname"] * 3)
    assert list(rules(calls)) == ["Read(//etc/hostname)"]
    assert not rules(calls + [refused("Bash", command)])


def test_words_in_a_commit_message_do_not_block():
    commit = "git commit -m \"$(cat <<'EOF'\nFix\n\nnpm test passes\nEOF\n)\""
    assert list(rules(approved("Bash", *NPM_TEST) + [refused("Bash", commit)])) == ["Bash(npm test *)"]
    unquoted = commit.replace("'EOF'", "EOF")
    assert not rules(approved("Bash", *NPM_TEST) + [refused("Bash", unquoted)])


@pytest.mark.parametrize(
    "prefix", ["bundle exec", "pipx run", "hatch run", "doppler run", "cross-env", "gtimeout 5"]
)
def test_command_runners_get_no_wildcard(prefix):
    assert not rules(approved("Bash", *[f"{prefix} {v}" for v in "abc"]))


@pytest.mark.parametrize(
    "command",
    [
        "gh repo delete x --yes",
        "gcloud sql instances delete x",
        "docker volume rm x",
        "docker system prune -af",
        "git stash clear",
        "aws s3api delete-bucket x",
        "bundle exec rm -rf x",
    ],
)
def test_nested_destructive_verbs(command):
    assert not rules(approved("Bash", *[command] * 5))


@pytest.mark.parametrize(
    "command", ['eslint "src/{a,b}.ts"', "python -u train.py", "node --test", "npm run clean"]
)
def test_ordinary_commands_still_get_exact_rules(command):
    assert list(rules(approved("Bash", *[command] * 3))) == [f"Bash({command})"]


@pytest.mark.parametrize(
    "command",
    [
        "cat <<'EOF'\nfoo \\\nEOF\nnpm test d\ncat <<'EOF'\nx\nEOF",
        "cat <<<'ls'\nnpm test d\nls",
        "# <<'ls'\nnpm test d\nls",
        "echo \"<<'ls'\"\nnpm test d\nls",
        "git commit -m \"$(cat <<'EOF'\nx\nEOF\n)\" && npm test d",
        'if true; then "npm" test "a;b"; fi',
    ],
)
def test_heredocs_and_quotes_cannot_hide_a_refused_command(command):
    assert not rules(approved("Bash", *NPM_TEST) + [refused("Bash", command)])


@pytest.mark.parametrize("command", ["deno run -", "uv run -", "psql", "pnpm dlx rimraf x", "gsudo ls"])
def test_programs_that_run_their_input(command):
    assert not rules(approved("Bash", *[command] * 5))
