"""What a run reads of its release and repository from GitHub."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import Clock
from door import Budget, Refused
from github import GitHub
from stubs import Answer
from stubs import GitHub as Server


@pytest.fixture
def run(environ: pytest.MonkeyPatch, clock: Clock) -> GitHub:
    return GitHub(Budget(600), pull_request=False)


def test_a_branch_holds_the_commit_or_not_or_github_does_not_say(
    run: GitHub, github: Server
) -> None:
    github.branches = {"main": 0, "release/1.x": 4, "next": None, "#50%": 1}
    after = [run.commits_after(name) for name in (*github.branches, "gone")]
    assert after == [0, 4, -1, 1, -1]
    # In full: a tag may have the branch's name.
    assert "/compare/refs%2Fheads%2Frelease%2F1.x..." in github.asked[1].path

    github.next["/compare/"] = [Answer(500)] * 5
    assert run.commits_after("main") is None


def test_every_file_of_the_release_is_listed(run: GitHub, github: Server) -> None:
    for n in range(101):
        github.attach(f"{n}.kcl", b"x")
    assert [asset["name"] for asset in run.assets()] == [f"{n}.kcl" for n in range(101)]


@pytest.mark.parametrize(
    ("now", "answers", "body"),
    [
        ({"id": 7, "body": "Corrected."}, [Answer(502)], "Corrected."),
        # Deleted since, or not to be had: what the event says is all there is.
        (None, [], "What changed."),
        ({"id": 7, "body": "Corrected."}, [Answer(500)] * 5, "What changed."),
    ],
)
def test_the_release_is_read_as_it_is_now(
    run: GitHub, github: Server, now: dict | None, answers: list[Answer], body: str
) -> None:
    github.release, github.next["/releases/7"] = now, answers
    assert run.release["body"] == body


def test_a_file_is_downloaded_whole_without_the_token(
    run: GitHub, github: Server, tmp_path: Path
) -> None:
    github.attach("a.kcl", b"the file")
    # GitHub's storage is another host, and refuses a request with the token.
    github.next["/storage/"] = [Answer(502), Answer(body=b"the f")]
    run.download(github.assets[0], tmp_path / "a.kcl")
    assert (tmp_path / "a.kcl").read_bytes() == b"the file"

    github.attach("old.kcl", b"before digests", digest=None)
    run.download(github.assets[1], tmp_path / "old.kcl")


@pytest.mark.parametrize("change", [{"digest": "sha256:00"}, {"size": 9}, {"id": 1}])
def test_a_file_that_is_not_the_release_s_is_refused(
    run: GitHub, github: Server, tmp_path: Path, change: dict
) -> None:
    github.attach("a.kcl", b"the file")
    with pytest.raises(Refused) as refused:
        run.download(github.assets[0] | change, tmp_path / "a.kcl")
    assert (refused.value.code, refused.value.stops_run) == (
        "RELEASE_FILE_UNREADABLE",
        False,
    )
