"""What Find decides for each listing, from the portal's plan, the release and the repository."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import files
import plan
import pytest
from conftest import Clock
from door import Budget, Refused
from github import GitHub
from stubs import Answer, recorded
from stubs import GitHub as Server

LINES = {
    "lines": {
        "1.x": {
            "python": "3.12",
            "builders": {"1.3.4": "c4" * 32},
            "kinds": ["KCL", "KPS"],
        }
    }
}


@pytest.fixture(autouse=True)
def lines(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "lines.json").write_text(json.dumps(LINES))
    monkeypatch.setattr(plan, "LINES", tmp_path / "lines.json")


@pytest.fixture
def source(tmp_path: Path) -> Path:
    for folder in ("bacnet", "line_speed", "field_tools", "pump_model"):
        (tmp_path / "source" / folder).mkdir(parents=True)
    return tmp_path / "source"


@pytest.fixture
def run(environ: pytest.MonkeyPatch, clock: Clock) -> GitHub:
    return GitHub(Budget(600), pull_request=False)


def links(recording: str = "release") -> dict[str, dict[str, Any]]:
    """The recording's links, by their listings' titles."""
    given = recorded(recording)["answer"]["links"]
    return {link["listing"]["title"]: link for link in given}


def planned(found: list[plan.Planned]) -> dict[str, tuple[str, str]]:
    return {entry.title: (entry.does, entry.code) for entry in found}


def test_a_file_is_the_release_s_or_the_folder_s_or_built_or_missing(
    run: GitHub, github: Server, source: Path
) -> None:
    github.attach("bacnet-ip-2.2.0.kpl", b"package")
    (source / "line_speed" / "Line.ONNX").write_bytes(b"model")
    (source / "pump_model" / "pump.onnx").write_bytes(files.LFS_POINTER + b"v1")
    found, builds = plan.make(list(links().values()), run, source)

    assert planned(found) == {
        "Energy library": ("BUILD", ""),
        "BACnet/IP": ("RELEASE_FILE", ""),
        "Line speed": ("COMMITTED_FILE", ""),
        "Field tools": ("BUILD", ""),
        # Git LFS's note of a model is not the model.
        "Pump model": ("REFUSE", "NO_RELEASE_FILE"),
    }
    by_title = {entry.title: entry for entry in found}
    assert by_title["Line speed"].path == "line_speed/Line.ONNX"
    assert by_title["Field tools"].built == {"line": "1.x", "builder": "1.3.4"}
    assert builds[1] == {
        "id": "8ea3006c-2-2-field-tools",
        "number": 2,
        "title": "Field tools",
        "kind": "kps",
        "extension": ".kps",
        "folder": "field_tools",
        "line": "1.x",
        "builder": "1.3.4",
        "python": "3.12",
        "name": "field-tools",
        "stack_platforms": "manylinux2014_x86_64",
    }
    assert [build["id"] for build in builds] == [e.id for e in found if e.id]


@pytest.mark.parametrize(
    ("names", "siblings", "expected"),
    [
        (["acme.kcl", "other-1.0.0.kcl"], 1, "acme.kcl"),
        (["acme-1.2.0.KCL", "other-1.0.0.kcl"], 2, "acme-1.2.0.KCL"),
        (["acme_tools-v1.2.0-rc.1.kcl"], 2, "acme_tools-v1.2.0-rc.1.kcl"),
        # One of the kind is a lone listing's whatever its name, and no one's among several.
        (["library.kcl", "notes.txt"], 1, "library.kcl"),
        (["library.kcl"], 2, None),
        # Another listing's file, whose name only starts like this one's.
        (["acme-pumps-1.2.0.kcl"], 2, None),
        (["notes.txt"], 1, None),
        (["acme.kcl", "acme_tools-1.2.0.kcl"], 2, "SEVERAL_RELEASE_FILES"),
        (["a.kcl", "b.kcl"], 1, "SEVERAL_RELEASE_FILES"),
    ],
)
def test_the_release_s_file_for_a_listing_is_picked_by_its_name(
    names: list[str], siblings: int, expected: str | None
) -> None:
    link = links()["Energy library"]
    link |= {"keys": ["acme_tools", "acme"], "siblings": siblings}
    try:
        found = plan.release_file(
            link, [{"name": name, "state": "uploaded"} for name in names]
        )
        taken = found and found["name"]
    except Refused as refused:
        taken = refused.code
    assert taken == expected


@pytest.mark.parametrize(
    ("branches", "states", "expected"),
    [
        # The branch that holds the commit, and the closest of two that do.
        ({"main": None, "release/1.x": 3}, ["", ""], ("release/1.x", True)),
        ({"main": 9, "release/1.x": 3}, ["", ""], ("release/1.x", True)),
        ({"main": 0, "release/1.x": 0}, ["", ""], ("main", True)),
        ({"main": None, "release/1.x": None}, ["", ""], ("main", False)),
        # A link the portal skips or refuses gives way to one it does not.
        ({"main": 0, "release/1.x": None}, ["skip", ""], ("release/1.x", False)),
        ({"main": 0, "release/1.x": None}, ["refused", ""], ("release/1.x", False)),
        ({"main": None, "release/1.x": 0}, ["refused", "skip"], ("release/1.x", True)),
        ({"main": 0, "release/1.x": 0}, ["skip", "skip"], ("main", None)),
    ],
)
def test_a_listing_publishes_through_one_of_its_links(
    run: GitHub,
    github: Server,
    branches: dict[str, int | None],
    states: list[str],
    expected: tuple[str, bool | None],
) -> None:
    github.branches = branches
    both = [copy.deepcopy(links()["Energy library"]) for _ in branches]
    for link, branch, state in zip(both, branches, states, strict=True):
        link["plan"]["branch"] = branch
        if state:
            link["plan"][state] = "Why." if state == "skip" else {"code": "BAD_TAG"}
    ((link, on_branch),) = plan.one_per_listing(both, run)
    assert (link["plan"]["branch"], on_branch) == expected


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"lock_sha256": "c3" * 32}, "BUILDER_NOT_LOCKED"),
        ({"builder": "1.3.5"}, "BUILDER_NOT_LOCKED"),
        ({"line": "2.x"}, "LINE_NOT_BUILT"),
        ({"python": "3.13"}, "LINE_NOT_BUILT"),
    ],
)
def test_a_builder_this_commit_does_not_lock_stops_the_run(
    run: GitHub, source: Path, change: dict[str, str], code: str
) -> None:
    given = links()
    given["Field tools"]["plan"]["build"] |= change
    with pytest.raises(Refused) as refused:
        plan.make(list(given.values()), run, source)
    assert (refused.value.code, refused.value.stops_run) == (code, True)


def test_a_folder_the_repository_does_not_have_is_not_built(
    run: GitHub, source: Path
) -> None:
    (source / "field_tools").rmdir()
    (source / "field_tools").symlink_to(source / "bacnet")
    found, builds = plan.make(list(links().values()), run, source)
    assert planned(found)["Field tools"] == ("REFUSE", "NO_FOLDER")
    assert [build["title"] for build in builds] == ["Energy library"]


def test_a_release_whose_files_github_does_not_list_builds_nothing_in_their_place(
    run: GitHub, github: Server, source: Path
) -> None:
    github.next["/assets"] = [Answer(500)] * 5
    found, builds = plan.make(list(links().values()), run, source)
    assert {code for _, code in planned(found).values()} == {"RELEASE_FILE_UNREADABLE"}
    assert builds == []


@pytest.mark.parametrize(
    ("late", "whole", "stops_after", "expected"),
    [
        # Taken once it is there, and not built in its place.
        ("energy_library-2.2.0.kcl", "", 3, ("RELEASE_FILE", "")),
        ("library.kcl", "", 3, ("RELEASE_FILE", "")),
        ("energy_library-2.2.0.kcl", "", None, ("REFUSE", "RELEASE_FILE_UNREADABLE")),
        # A whole file that is the listing's leaves nothing to wait for.
        ("other.kcl", "energy_library-2.2.0.kcl", None, ("RELEASE_FILE", "")),
        ("notes.txt", "", None, ("BUILD", "")),
    ],
)
def test_a_file_still_uploading_to_the_release_is_waited_for(
    run: GitHub,
    github: Server,
    source: Path,
    clock: Clock,
    late: str,
    whole: str,
    stops_after: int | None,
    expected: tuple[str, str],
) -> None:
    if whole:
        github.attach(whole, b"whole")
    github.attach(late, b"late", state="starter")
    waiting = [[github.assets[-1]]] * (stops_after or 0)
    ended = [github.assets[-1] | {"state": "uploaded"}]
    if stops_after:
        github.next["/assets"] = [Answer(body=body) for body in (*waiting, ended)]
    found, builds = plan.make([links()["Energy library"]], run, source)
    assert planned(found) == {"Energy library": expected}
    assert len(builds) == (expected[0] == "BUILD")
    if stops_after:
        assert len(clock.waits) == stops_after
    elif expected[0] == "REFUSE":
        assert late in found[0].why
        # The job still has time to look at the branches and write its plan.
        assert clock.now < 300
    else:
        assert clock.waits == []


def test_the_portal_s_word_on_a_listing_is_kept(run: GitHub, source: Path) -> None:
    for recording, does, code in (
        ("release-refused", "REFUSE", "LINKED_BY_GONE"),
        ("release-skipped", "SKIP", ""),
    ):
        ((entry,), builds) = plan.make(list(links(recording).values()), run, source)
        assert (entry.does, entry.code, builds) == (does, code, [])
        assert entry.why


def test_a_pull_request_has_nothing_to_check_where_nothing_is_built(
    environ: pytest.MonkeyPatch, source: Path, clock: Clock
) -> None:
    environ.setenv("GITHUB_EVENT_NAME", "pull_request")
    run = GitHub(Budget(600), pull_request=True)
    found, builds = plan.make(list(links().values()), run, source)
    assert planned(found) == {
        "Energy library": ("BUILD", ""),
        "BACnet/IP": ("SKIP", ""),
        "Line speed": ("SKIP", ""),
        "Field tools": ("BUILD", ""),
        "Pump model": ("SKIP", ""),
    }
    assert len(builds) == 2


@pytest.mark.parametrize(
    ("pull_request", "expected"),
    [(False, ("REFUSE", "BUILD_OUTPUT")), (True, ("SKIP", ""))],
    ids=["release", "pull-request"],
)
def test_a_listing_past_the_builds_of_one_run_is_not_built(
    environ: pytest.MonkeyPatch,
    source: Path,
    clock: Clock,
    pull_request: bool,
    expected: tuple[str, str],
) -> None:
    environ.setattr(plan, "MAX_BUILDS", 1)
    if pull_request:
        environ.setenv("GITHUB_EVENT_NAME", "pull_request")
    run = GitHub(Budget(600), pull_request)
    found, builds = plan.make(list(links().values()), run, source)
    assert planned(found)["Energy library"] == ("BUILD", "")
    assert planned(found)["Field tools"] == expected
    why = {entry.title: entry.why for entry in found}["Field tools"]
    assert why.startswith("A run builds 1 listings at most")
    assert [build["number"] for build in builds] == [1]


def test_a_run_the_portal_does_not_know_as_the_workflow_s_stops(
    run: GitHub, source: Path
) -> None:
    link = links()["Energy library"] | {"plan": None}
    with pytest.raises(Refused, match="not a copy") as refused:
        plan.make([link], run, source)
    assert refused.value.code == "WORKFLOW_NOT_ACCEPTED"
