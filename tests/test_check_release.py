"""A release's number says what it does to a caller that names v1."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import check_release
import pytest
from check_release import ROOT, Wrong, git

PUBLISH = ".github/workflows/publish.yml"
JOBS = "\njobs:\n"
NEW_JOB = f"{JOBS}  attest:\n    name: Attest\n    permissions:\n      contents: "
INPUT = "      portal:\n"
NEW_INPUT = "      dry-run:\n        type: boolean\n" + INPUT

type Edit = Callable[[Path], None]


class Repository:
    """The files a release is judged by, in a history of their own."""

    def __init__(self, root: Path) -> None:
        self.root = root
        git("init", "--quiet", "--initial-branch=main", root=root)
        with (root / ".git" / "config").open("a", encoding="utf-8") as config:
            config.write("[user]\nname = Test\nemail = test@example.com\n")
            config.write("[commit]\ngpgsign = false\n[tag]\ngpgsign = false\n")
        for folder in ("contract", "examples", "locks"):
            shutil.copytree(ROOT / folder, root / folder)
        (root / PUBLISH).parent.mkdir(parents=True)
        shutil.copy(ROOT / PUBLISH, root / PUBLISH)
        (root / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
        self.commit()

    def commit(self, *edits: Edit) -> None:
        for edit in edits:
            edit(self.root)
        git("add", "--all", root=self.root)
        git("commit", "--quiet", "--message", "A change", root=self.root)

    def tag(self, name: str) -> None:
        git("tag", name, root=self.root)

    def refusal(self, version: str) -> str:
        """Why the version is refused; blank when it is right."""
        try:
            check_release.check(self.root, version)
        except Wrong as wrong:
            return str(wrong)
        return ""


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    return Repository(tmp_path)


def replaced(path: str, old: str, new: str) -> Edit:
    def edit(root: Path) -> None:
        text = (root / path).read_text(encoding="utf-8")
        assert old in text
        (root / path).write_text(text.replace(old, new, 1), encoding="utf-8")

    return edit


def json_of(path: str, change: Callable[[Any], None]) -> Edit:
    def edit(root: Path) -> None:
        content = json.loads((root / path).read_text(encoding="utf-8"))
        change(content)
        (root / path).write_text(json.dumps(content), encoding="utf-8")

    return edit


def written(path: str) -> Edit:
    def edit(root: Path) -> None:
        (root / path).write_text("More.\n", encoding="utf-8")

    return edit


def builders(change: Callable[[dict[str, str]], None]) -> Edit:
    return json_of(
        "locks/lines.json", lambda table: change(table["lines"]["1.x"]["builders"])
    )


def codes(change: Callable[[dict[str, Any]], None]) -> Edit:
    return json_of("contract/codes.json", change)


def fields(change: Callable[[dict[str, Any]], None]) -> Edit:
    return json_of(
        "contract/results.schema.json",
        lambda schema: change(schema["items"]["properties"]),
    )


NEW_CODE = {"retry": "never", "stops_run": True, "reported": True, "meaning": "New."}


@pytest.mark.parametrize(
    ("edit", "right"),
    [
        (written("CHANGELOG.md"), "v1.2.4"),
        (written("scripts.py"), "v1.2.4"),
        (codes(lambda c: c["BAD_TAG"].update(meaning="Clearer.")), "v1.2.4"),
        (codes(lambda c: c.update(NEW=NEW_CODE)), "v1.3.0"),
        (builders(lambda b: b.update({"1.3.4": "a" * 64})), "v1.3.0"),
        # An unsafe package is a reason to take a lock away.
        (builders(dict.clear), "v1.3.0"),
        (replaced(PUBLISH, INPUT, NEW_INPUT), "v1.3.0"),
        (replaced(PUBLISH, JOBS, f"{NEW_JOB}read\n"), "v1.3.0"),
        (fields(lambda f: f["outcome"]["enum"].append("HELD")), "v1.3.0"),
        (fields(lambda f: f.update(size={"type": "integer"})), "v1.3.0"),
        (replaced("examples/marketplace.yml", "Ai-OPs", "The"), "v1.3.0"),
        (json_of("contract/door.schema.json", lambda s: s.update(more={})), "v1.3.0"),
    ],
)
def test_the_number_follows_what_changed(
    repository: Repository, edit: Edit, right: str
) -> None:
    repository.tag("v1.0.0")
    repository.commit(written("one"))
    repository.tag("v1.2.3")
    repository.commit(edit)
    assert repository.refusal(right) == ""
    for other in {"v1.2.4", "v1.3.0", "v1.4.0"} - {right}:
        assert f"This commit is {right}, not {other}." in repository.refusal(other)


@pytest.mark.parametrize(
    ("edit", "problem"),
    [
        (
            replaced(PUBLISH, "      portal:\n", "      site:\n"),
            "takes away the input portal",
        ),
        (
            replaced(PUBLISH, "default: production", "default: dev"),
            "changes the input portal",
        ),
        (
            replaced(
                PUBLISH,
                INPUT,
                f"      key:\n        type: string\n        required: true\n{INPUT}",
            ),
            "requires the input key",
        ),
        (
            replaced(PUBLISH, "      results:\n", "      result:\n"),
            "takes away the output results",
        ),
        (replaced(PUBLISH, "name: Find\n", "name: Plan\n"), "changes the job find"),
        (
            replaced(
                PUBLISH,
                "    permissions:\n      contents: read\n    strategy:",
                "    permissions:\n      contents: write\n    strategy:",
            ),
            "changes the job build",
        ),
        # Callers grant their first release's permissions, and no run of theirs would start.
        (replaced(PUBLISH, JOBS, f"{NEW_JOB}write\n"), "adds the job attest with"),
        (codes(lambda c: c.pop("BAD_TAG")), "takes away the code BAD_TAG"),
        (
            codes(lambda c: c["BAD_TAG"].update(stops_run=True)),
            "changes the code BAD_TAG",
        ),
        (fields(lambda f: f.pop("url")), "takes away the result's url"),
        (
            json_of(
                "contract/results.schema.json",
                lambda schema: schema["items"]["required"].remove("url"),
            ),
            "changes the result's url",
        ),
        (fields(lambda f: f["outcome"]["enum"].remove("SKIPPED")), "outcome SKIPPED"),
        (
            fields(lambda f: f["version"].update(type="number")),
            "changes the result's version",
        ),
        (
            json_of("contract/portals.json", lambda p: p.pop("dev")),
            "takes away the portal dev",
        ),
        (
            json_of("contract/portals.json", lambda p: p["dev"].update(audience="x")),
            "changes the portal dev",
        ),
        (
            builders(lambda b: b.update({"1.3.3": "a" * 64})),
            "changes the lock of 1.3.3",
        ),
    ],
)
def test_what_breaks_a_caller_is_no_v1(
    repository: Repository, edit: Edit, problem: str
) -> None:
    repository.tag("v1.0.0")
    repository.commit(edit)
    assert problem in repository.refusal("v1.1.0")


def test_the_approver_reads_that_a_lock_goes(repository: Repository) -> None:
    repository.tag("v1.0.0")
    repository.commit(builders(dict.clear))
    assert check_release.check(repository.root, "v1.1.0") == [
        "It takes away the lock of 1.3.3 for Koios 1.x.",
        "It changes locks/lines.json.",
    ]


def test_a_portal_coming_into_service_is_a_patch(repository: Repository) -> None:
    repository.tag("v1.0.0")
    repository.commit(
        json_of(
            "contract/portals.json", lambda p: p["production"].update(in_service=True)
        )
    )
    assert repository.refusal("v1.0.1") == ""


def test_pre_releases_count_up_to_their_release(repository: Repository) -> None:
    assert repository.refusal("v1.0.0-rc.2")
    assert repository.refusal("v1.0.0-rc.1") == ""
    repository.tag("v1.0.0-rc.1")
    # Made again after a step failed.
    assert repository.refusal("v1.0.0-rc.1") == ""
    repository.commit(written("one"))
    assert "released already" in repository.refusal("v1.0.0-rc.1")
    assert repository.refusal("v1.0.0-rc.2") == ""
    # What a pre-release had is no promise.
    assert repository.refusal("v1.0.0") == ""


@pytest.mark.parametrize(
    "version",
    ["1.0.0", "v2.0.0", "v1.0", "v1.0.00", "v1.0.0-rc.0", "v1", "v1.0.0-beta"],
)
def test_another_form_of_number_is_refused(
    repository: Repository, version: str
) -> None:
    assert "is not v1, a minor and a patch" in repository.refusal(version)


def test_a_release_changes_something_and_follows_the_last(
    repository: Repository,
) -> None:
    repository.tag("v1.0.0")
    assert repository.refusal("v1.0.1") == "Nothing changed since v1.0.0."
    git("switch", "--quiet", "--create", "side", root=repository.root)
    repository.commit(written("one"))
    repository.tag("v1.0.1")
    git("switch", "--quiet", "main", root=repository.root)
    repository.commit(written("two"))
    assert repository.refusal("v1.0.2") == "v1.0.1 is not on main."


def test_the_notes_are_the_changelog_s_section(repository: Repository) -> None:
    changelog = (
        "# Changelog\n\n## v1.1.0\n\n- **More.** `a`\n\n## v1.0.0\n\nFirst.\n\n## v0\n"
    )
    (repository.root / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    assert check_release.notes(repository.root, "v1.1.0-rc.3") == "- **More.** `a`"
    for missing in ("v1.2.0", "v0"):
        with pytest.raises(Wrong, match="has no section"):
            check_release.notes(repository.root, missing)
