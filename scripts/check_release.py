"""Say whether a release has the right number, from what changed since the last one.

    check_release.py v1.3.0          refuse a wrong number, or say what changed
    check_release.py v1.3.0-rc.1     the same, for a pre-release of it

Callers name v1, so nothing they or a portal rely on may change or go away while the
number starts with v1. What can only be added to is in ``promises``. A release that
adds one, or changes what a file is built with or the door it speaks to, is the next
minor. So is one that takes a lock away, which only an unsafe package is a reason for.
Any other change is the next patch.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import runner
import yaml
from check_repo import SIGNS_IN

ROOT = Path(__file__).resolve().parent.parent
PUBLISH = ".github/workflows/publish.yml"
LINES = "locks/lines.json"
_TAG = re.compile(r"v1\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-rc\.([1-9]\d*))?")
# What a run does on a code. The rest of its row is for people.
RULES = ("retry", "stops_run", "reported")
# A change to one of these is a minor, whatever it is.
MINOR = (LINES, "contract/door.schema.json", "examples/")

type Read = Callable[[str], str]
type Number = tuple[int, int]


class Wrong(Exception):
    """Why the release may not be made."""


def git(*command: str, root: Path = ROOT) -> str:
    done = subprocess.run(
        ["git", *command], cwd=root, capture_output=True, text=True, check=False
    )
    if done.returncode:
        raise Wrong(f"git {command[0]} failed: {done.stderr.strip()}")
    return done.stdout


# ── What a release promises ────────────────────────────────────────────


def promises(read: Read) -> dict[str, Any]:
    """What can be added to and not changed, each by a name for people."""
    workflow = yaml.safe_load(read(PUBLISH))
    # YAML 1.1 reads the key on as true.
    call = workflow.get("on", workflow.get(True))["workflow_call"]
    codes, portals = (
        json.loads(read(f"contract/{name}.json")) for name in ("codes", "portals")
    )
    result = json.loads(read("contract/results.schema.json"))["items"]
    kept: dict[str, Any] = {}
    for name, given in call["inputs"].items():
        kept[f"the input {name}"] = {
            "type": given["type"],
            "required": given.get("required", False),
            "default": given.get("default"),
        }
    for name in call["outputs"]:
        kept[f"the output {name}"] = True
    for name, job in workflow["jobs"].items():
        # A caller marks the job's check as required by its name, and grants no more
        # than its own file says.
        kept[f"the job {name}"] = {k: job[k] for k in ("name", "permissions")}
    for name, portal in portals.items():
        kept[f"the portal {name}"] = {k: portal[k] for k in ("url", "audience")}
    for code, row in codes.items():
        kept[f"the code {code}"] = {k: row[k] for k in RULES}
    for name, field in result["properties"].items():
        kept[f"the result's {name}"] = {
            k: v for k, v in field.items() if k not in ("description", "enum")
        } | {"required": name in result["required"]}
        for value in field.get("enum", []):
            kept[f"the result's {name} {value}"] = True
    return kept


def locks(read: Read) -> dict[str, str]:
    return {
        f"the lock of {builder} for Koios {line}": sha256
        for line, row in json.loads(read(LINES))["lines"].items()
        for builder, sha256 in row["builders"].items()
    }


def breaks(old: dict[str, Any], new: dict[str, Any]) -> Iterator[str]:
    for name, was in old.items():
        if name not in new:
            yield f"It takes away {name}."
        elif new[name] != was:
            yield f"It changes {name} from {json.dumps(was)} to {json.dumps(new[name])}."
    for name in new.keys() - old.keys():
        if name.startswith("the input ") and new[name]["required"]:
            yield f"It requires {name}, which no caller gives."
        if name.startswith("the job "):
            asks = new[name]["permissions"]
            if not isinstance(asks, dict) or not asks.items() <= SIGNS_IN.items():
                # GitHub starts no job of a run in which one asks for more than the caller grants.
                yield f"It adds {name} with the permissions {asks}, and callers grant {SIGNS_IN}."


def compared(old: Read, new: Read, files: list[str]) -> list[str]:
    """Why the release is a minor; empty for a patch. ``Wrong`` when no v1 may be it."""
    before, after = promises(old), promises(new)
    held, holds = locks(old), locks(new)
    kept = {name: held[name] for name in held.keys() & holds.keys()}
    if broken := [*breaks(before, after), *breaks(kept, holds)]:
        raise Wrong(" ".join(["No v1 release may do this.", *broken]))
    return [
        *(f"It adds {name}." for name in after if name not in before),
        *(f"It takes away {name}." for name in held if name not in holds),
        *(f"It changes {file}." for file in files if file.startswith(MINOR)),
    ]


# ── The number ─────────────────────────────────────────────────────────


def number(tag: str) -> tuple[Number, int]:
    """The tag's minor and patch, and its pre-release number, 0 for a full release."""
    found = _TAG.fullmatch(tag)
    if not found:
        raise Wrong(
            f"{tag} is not v1, a minor and a patch, such as v1.2.0 or v1.2.0-rc.1."
        )
    return (int(found[1]), int(found[2])), int(found[3] or 0)


def released(root: Path, wanted: str) -> dict[tuple[Number, int], str]:
    """The tags of the releases before this one. A run made again finds its own."""
    head = git("rev-parse", "HEAD", root=root).strip()
    listed = git(
        "for-each-ref",
        "--format=%(refname:strip=2) %(objectname)",
        "refs/tags",
        root=root,
    )
    at = dict(line.split() for line in listed.splitlines())
    if at.get(wanted, head) != head:
        raise Wrong(f"{wanted} is released already, from another commit.")
    return {number(tag): tag for tag in at if tag != wanted and _TAG.fullmatch(tag)}


def next_number(root: Path, before: dict[Number, str]) -> tuple[str, list[str]]:
    """The full release this commit would be, and why."""
    if not before:
        return "v1.0.0", ["It is the first release."]
    (minor, patch), last = max(before.items())
    if not git("tag", "--list", last, "--merged", "HEAD", root=root):
        raise Wrong(f"{last} is not on main.")
    files = git("diff", "--name-only", last, "HEAD", root=root).splitlines()
    if not files:
        raise Wrong(f"Nothing changed since {last}.")
    minors = compared(
        lambda path: git("show", f"{last}:{path}", root=root),
        lambda path: git("show", f"HEAD:{path}", root=root),
        files,
    )
    if minors:
        return f"v1.{minor + 1}.0", minors
    return f"v1.{minor}.{patch + 1}", [f"It adds nothing to {last}."]


def check(root: Path, wanted: str) -> list[str]:
    """Why the number is right. ``Wrong`` when it is not."""
    (of, rc), before = number(wanted), released(root, wanted)
    right, why = next_number(root, {n: tag for (n, c), tag in before.items() if not c})
    if number(right)[0] != of:
        raise Wrong(" ".join([f"This commit is {right}, not {wanted}.", *why]))
    candidate = 1 + max((c for n, c in before if n == of), default=0)
    if rc and rc != candidate:
        raise Wrong(f"The next pre-release is {right}-rc.{candidate}.")
    return why


def notes(root: Path, wanted: str) -> str:
    """The changelog's section for the number, which is the release's text."""
    version = wanted.partition("-")[0]
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    for section in re.split(r"^## ", changelog, flags=re.M)[1:]:
        title, _, text = section.partition("\n")
        if title.strip() == version and text.strip():
            return text.strip()
    raise Wrong(f"CHANGELOG.md has no section ## {version}.")


def main(argv: list[str]) -> int:
    (wanted,) = argv
    try:
        if runner.env("GITHUB_REF") != "refs/heads/main":
            raise Wrong("Release from main.")
        why, text = check(ROOT, wanted), notes(ROOT, wanted)
    except Wrong as wrong:
        runner.error(wrong)
        return 1
    print("\n".join(why))
    runner.output("notes", text)
    runner.summary(f"# {wanted}", "", *(f"- {runner.markdown(line)}" for line in why))
    runner.summary("", text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
