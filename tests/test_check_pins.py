"""An action that runs in a publisher's repository is GitHub's own code, which nobody can change."""

from __future__ import annotations

from pathlib import Path

import check_pins
import pytest

COMMIT, OTHER = "a" * 40, "b" * 40
PIN = f"uses: actions/checkout@{COMMIT} # v7.0.1"


def found(root: Path, *steps: str) -> list[str]:
    workflows = root / ".github" / "workflows"
    workflows.mkdir(parents=True)
    listed = "".join(f"      - {step}\n" for step in steps)
    text = f"jobs:\n  a:\n    steps:\n{listed}"
    (workflows / "a.yml").write_text(text, encoding="utf-8")
    return check_pins.problems(root)


def test_a_pinned_action_passes(tmp_path: Path) -> None:
    named = "name: Check out\n        " + PIN
    assert found(tmp_path, PIN, named, "run: echo uses # uses: nothing") == []


@pytest.mark.parametrize(
    ("steps", "problem"),
    [
        (["uses: actions/checkout@v7"], "write it as"),
        ([f"uses: actions/checkout@{COMMIT[:12]} # v7.0.1"], "write it as"),
        ([f"uses: actions/checkout@{COMMIT}"], "write it as"),
        (["uses: ./.github/actions/build"], "write it as"),
        (["uses: docker://alpine:3"], "write it as"),
        ([f"'uses': actions/checkout@{COMMIT} # v7.0.1"], "write it as"),
        ([f"{{ uses: someone/build@{COMMIT} }}"], "write it as"),
        ([f"uses: someone/build@{COMMIT} # v1.0.0"], "not one of GitHub's own"),
        ([PIN, PIN.replace(COMMIT, OTHER)], "another commit"),
        ([PIN, f'"us\\x65s": someone/build@{COMMIT}'], "not on a line of its own"),
    ],
)
def test_anything_else_does_not(tmp_path: Path, steps: list[str], problem: str) -> None:
    (only,) = found(tmp_path, *steps)
    assert problem in only
