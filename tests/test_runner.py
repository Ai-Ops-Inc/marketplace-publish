"""What reaches a step's log, outputs and summary, whatever text it is given."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import runner

HOSTILE = "a\n::error::b\r##[group]c\x1b[31m\u202e\u2028::add-mask::d%0A"


@pytest.mark.parametrize(
    "say", [runner.notice, runner.warning, runner.error, runner.log]
)
def test_text_starts_no_command_and_no_line(
    say, capsys: pytest.CaptureFixture[str]
) -> None:
    say(HOSTILE)
    said = capsys.readouterr().out
    kind = f"::{say.__name__}::" if say is not runner.log else "- "
    assert said.startswith(kind) and said.endswith("\n") and said.count("\n") == 1
    assert not {"\r", "\x1b", "\u202e", "\u2028"} & set(said)
    # GitHub reads a command only at the start of a line, and ##[ anywhere in one.
    assert "##[" not in said
    assert "%0A" not in said or kind == "- "


def test_an_output_is_one_line_of_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    value = {"title": "a\nplan<<EOF\u2028\x85"}
    runner.output("plan", value)
    runner.output("publish", False)
    first, second, end = (tmp_path / "output").read_text().split("\n")
    assert json.loads(first.removeprefix("plan=")) == value
    assert first.isascii()
    assert (second, end) == ("publish=false", "")


def test_markdown_shows_the_text_and_no_markup() -> None:
    shown = runner.markdown("a | b\n<img src=x> [l](https://x.test) @ops `c` #1 é")
    assert shown == (
        r"a \| b \<img src\=x\> \[l\]\(https\:\/\/x\.test\) \@ops \`c\` \#1 é"
    )
