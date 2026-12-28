"""Check that every action the workflows run is GitHub's own and pinned to one commit.

The actions of publish.yml run in publishers' repositories. A tag can be moved to
other code, and a commit cannot, so each ``uses:`` names a full commit with its
tag in a comment. ``./`` is refused, because in a called workflow it is a path in
the caller's repository. zizmor checks in CI that each tag names its commit.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
_LINE = re.compile(r"\s*(?:- )?uses: (\S+?)@([0-9a-f]{40}) # (v\d+\.\d+\.\d+)")
_USES = re.compile(r"\buses\b[\"']?\s*:")


def used(document: Any) -> Iterator[str]:
    """Every ``uses`` of a workflow, as GitHub reads it."""
    if isinstance(document, dict):
        for key, value in document.items():
            if key == "uses":
                yield str(value)
            else:
                yield from used(value)
    elif isinstance(document, list):
        for item in document:
            yield from used(item)


def problems(root: Path = ROOT) -> list[str]:
    found: list[str] = []
    pinned: dict[str, tuple[str, str]] = {}
    github = root / ".github"
    for path in sorted([*github.rglob("*.yml"), *github.rglob("*.yaml")]):
        text = path.read_text(encoding="utf-8")
        where = path.relative_to(root).as_posix()
        read, before = list[str](), len(found)
        for number, line in enumerate(text.splitlines(), start=1):
            if not _USES.search(line.partition("#")[0]):
                continue
            at = f"{where}, line {number}"
            pin = _LINE.fullmatch(line)
            if pin is None:
                found.append(
                    f"{at}: write it as uses: owner/action@<full commit> # vX.Y.Z."
                )
                continue
            action, commit, tag = pin.groups()
            read.append(f"{action}@{commit}")
            if not action.startswith("actions/"):
                found.append(f"{at}: {action} is not one of GitHub's own actions.")
            if pinned.setdefault(action, (commit, tag)) != (commit, tag):
                found.append(
                    f"{at}: {action} is pinned to another commit in another place."
                )
        if len(found) == before and read != list(used(yaml.safe_load(text))):
            found.append(f"{where} has a uses that is not on a line of its own.")
    return found


def main() -> int:
    found = problems()
    print("\n".join(found) or "Every action is pinned.")
    return bool(found)


if __name__ == "__main__":
    sys.exit(main())
