import pytest
from helpers import call

from approval_miner.rules import Rule, cover, never_prompts
from approval_miner.shell import split


@pytest.mark.parametrize(
    "command, parts",
    [
        ("npm test", ["npm test"]),
        ("cd web && npm test 2>&1 | tail -5", ["cd web", "npm test", "tail -5"]),
        ("a; b & c\nd || e", ["a", "b", "c", "d", "e"]),
        ("echo 'a && b' \"c | d\"", ["echo 'a && b' \"c | d\""]),
        ("timeout 30s npm test >/dev/null 2>&1", ["npm test"]),
        ("npm \\\n test", ["npm   test"]),
    ],
)
def test_split(command, parts):
    assert split(command) == parts


@pytest.mark.parametrize(
    "command",
    [
        "echo $(rm -rf x)",
        "echo `id`",
        'echo "$(id)"',
        "cat <<EOF\nx\nEOF",
        "echo x > file",
        "echo x >/dev/nullified",
        "for f in *; do rm $f; done",
        "(cd x; rm y)",
        "FOO=1 npm test",
        "echo 'open",
        "npm test # note",
        "diff <(a) <(b)",
        "",
        "echo x 2>&1file",
    ],
)
def test_opaque(command):
    assert split(command) is None


@pytest.mark.parametrize(
    "rule, command, ok",
    [
        ("Bash(npm test *)", "npm test", True),
        ("Bash(npm test *)", "npm test -- a b", True),
        ("Bash(npm test *)", "npm tester", False),
        ("Bash(npm test:*)", "npm test x", True),
        ("Bash(npm test)", "npm test x", False),
        ("Bash(npm test *)", "npm test && rm -rf /", False),
        ("Bash(npm test *)", "npm test $(rm -rf /)", False),
    ],
)
def test_bash_match(rule, command, ok):
    assert bool(cover(call("Bash", command), [Rule.parse(rule)])) is ok


def test_path_match_resolves_dotdot():
    rule = [Rule.parse("Edit(//work/app/src/**)")]
    assert cover(call("Write", "/work/app/src/a.py"), rule)
    assert not cover(call("Write", "/work/app/src/../.env"), rule)
    assert not cover(call("Write", "/work/app/src2/a.py"), rule)
    assert not cover(call("Read", "/work/app/src/a.py"), rule)


def test_host_match_is_exact():
    rule = [Rule.parse("WebFetch(domain:docs.python.org)")]
    assert cover(call("WebFetch", "https://docs.python.org/3/"), rule)
    assert not cover(call("WebFetch", "https://docs.python.org.evil.com/"), rule)
    assert not cover(call("WebFetch", "https://docs.python.org@evil.com/"), rule)


@pytest.mark.parametrize(
    "text",
    [
        "Bash(*)",
        "Bash(:*)",
        "Edit(/src/**)",
        "WebFetch(example.com)",
        "Write(//a/b)",
        "nope(",
        "",
    ],
)
def test_rejects_bad_rules(text):
    with pytest.raises(ValueError):
        Rule.parse(text)


def test_read_only():
    assert never_prompts("git diff HEAD~1")
    assert never_prompts("ls src")
    assert not never_prompts("cat /etc/passwd")
    assert not never_prompts("cat ../secret")
    assert not never_prompts("git diff --output=x")
    assert not never_prompts("git push")
