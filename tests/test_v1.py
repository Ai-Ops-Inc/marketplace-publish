"""v1 names only what every portal in service signs runs in at, and nothing it rests on changes unseen."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import check_v1
import door
import pytest
import stubs
import watch
from check_pins import ROOT
from conftest import Clock
from door import Budget, Refused
from github import GitHub
from shapes import misfits
from stubs import CONTRACT, Answer

OLD, NEW, OTHER = "a" * 40, "b" * 40, "c" * 40
ACCEPTED = "GET workflow-releases"


def release(tag: str, **changed: Any) -> dict[str, Any]:
    return {
        "tag_name": tag,
        "draft": False,
        "prerelease": "-rc." in tag,
        "immutable": True,
    } | changed


def entry(tag: str, sha: str, expires_at: str | None = None) -> dict[str, Any]:
    return {
        "tag": tag,
        "sha": sha,
        "accepted_at": "2027-01-04T15:00:00+00:00",
        "expires_at": expires_at,
    }


def test_the_accepted_releases_have_the_door_s_shape() -> None:
    schema = json.loads((CONTRACT / "door.schema.json").read_text(encoding="utf-8"))
    shape = schema["endpoints"][ACCEPTED]["answers"]["200"]
    until = "2027-01-18T15:00:00+00:00"
    answer = {"releases": [entry("v1.0.0", OLD), entry("v1.1.0-rc.1", NEW, until)]}
    assert misfits(answer, schema["answers"][shape], schema) == []


class Repository:
    """The repository on GitHub as it should be, by the path of each answer, for a test to change."""

    def __init__(self) -> None:
        self.tags = {"v1": OLD, "v1.0.0": OLD, "v1.1.0": NEW}
        self.releases = {tag: release(tag) for tag in ("v1.0.0", "v1.1.0")}
        self.branches = ["main", "dependabot/uv/tools-1"]
        # What GitHub compares the release to; None when it does not answer.
        self.on_main: str | None = "behind"
        self.answers: dict[str, Any] = {
            "": {
                "default_branch": "main",
                "private": False,
                "archived": False,
                "has_issues": False,
                "has_wiki": False,
                "has_discussions": False,
            },
            "private-vulnerability-reporting": {"enabled": True},
            "rules/branches/main": [
                # The organization's own ruleset, and the repository's.
                pull_request(approvals=0, owners=False),
                pull_request(approvals=1, owners=True, dismiss_stale=True),
                {"type": "deletion"},
                {"type": "non_fast_forward"},
                {
                    "type": "required_status_checks",
                    "parameters": {"required_status_checks": [{"context": "ci-ok"}]},
                },
            ],
            "rulesets": [
                {"id": 1, "target": "branch", "enforcement": "active"},
                {"id": 2, "target": "tag", "enforcement": "active"},
            ],
            "rulesets/2": {
                "conditions": {
                    "ref_name": {"include": ["refs/tags/v*"], "exclude": []}
                },
                "rules": [{"type": t} for t in ("creation", "update", "deletion")],
            },
            "environments/release": environment({"protected_branches": True}),
            "environments/v1": environment({"custom_branch_policies": True}),
            "environments/v1/deployment-branch-policies": {
                "branch_policies": [{"name": "main"}]
            },
        }

    def answer(self, path: str) -> Any:
        path, _, _ = path.partition("?")
        if path == "git/matching-refs/tags/v":
            return [
                {"ref": f"refs/tags/{tag}", "object": {"type": "commit", "sha": sha}}
                for tag, sha in self.tags.items()
            ]
        if path == "releases":
            return [each for each in self.releases.values() if not each["draft"]]
        if path.startswith("releases/tags/"):
            return self.releases.get(path.removeprefix("releases/tags/"))
        if path == "branches":
            return [{"name": name} for name in self.branches]
        if path.startswith("compare/refs%2Fheads%2Fmain..."):
            if self.on_main is None:
                raise Refused("GITHUB_UNREACHABLE", "GitHub did not answer.")
            return {"status": self.on_main, "behind_by": 2}
        return self.answers.get(path)


def pull_request(
    approvals: int, owners: bool, dismiss_stale: bool = False, last_push: bool = False
) -> dict[str, Any]:
    return {
        "type": "pull_request",
        "parameters": {
            "required_approving_review_count": approvals,
            "require_code_owner_review": owners,
            "dismiss_stale_reviews_on_push": dismiss_stale,
            "require_last_push_approval": last_push,
        },
    }


def environment(policy: dict[str, bool] | None) -> dict[str, Any]:
    reviewers = {
        "type": "required_reviewers",
        "prevent_self_review": True,
        "reviewers": [{"type": "User"}],
    }
    return {
        "protection_rules": [{"type": "branch_policy"}, reviewers],
        "deployment_branch_policy": policy,
        "can_admins_bypass": False,
    }


@pytest.fixture
def repository(monkeypatch: pytest.MonkeyPatch) -> Repository:
    found = Repository()
    monkeypatch.setattr(GitHub, "get", lambda self, path="": found.answer(path))
    return found


@pytest.fixture
def portals(
    monkeypatch: pytest.MonkeyPatch, environ: pytest.MonkeyPatch, clock: Clock
) -> Iterator[dict[str, stubs.Portal]]:
    """Two portals in service that accept both releases, and one that is not in service."""
    environ.setenv("GITHUB_REF", "refs/heads/main")
    servers = {"production": stubs.Portal(), "dev": stubs.Portal()}
    table = {
        name: {"url": server.url, "audience": name, "in_service": True}
        for name, server in servers.items()
    }
    closed = {"url": "http://127.0.0.1:1", "audience": "next", "in_service": False}
    monkeypatch.setattr(door, "PORTALS", table | {"next": closed})
    monkeypatch.setattr(check_v1, "PORTALS", door.PORTALS)
    for server in servers.values():
        accepts(server, entry("v1.1.0", NEW), entry("v1.0.0", OLD))
    yield servers
    for server in servers.values():
        server.close()


def accepts(portal: stubs.Portal, *releases: dict[str, Any]) -> None:
    portal.answers[ACCEPTED] = [Answer(body={"releases": list(releases)})]


def test_v1_moves_to_a_release_every_portal_accepts(
    repository: Repository, portals: dict[str, stubs.Portal], tmp_path: Path
) -> None:
    assert check_v1.main(["v1.1.0"]) == 0
    assert stubs.outputs(tmp_path) == {"sha": NEW, "was": OLD}
    summary = (tmp_path / "summary.md").read_text()
    assert f"compare/{OLD}...{NEW}" in summary
    # Someone who opens that portal and forgets the file sees it here.
    assert "Not asked: next, which contract/portals.json says" in summary


def test_v1_goes_back_and_is_made(
    repository: Repository, portals: dict[str, stubs.Portal], tmp_path: Path
) -> None:
    repository.tags["v1"] = NEW
    assert check_v1.main(["v1.0.0"]) == 0
    del repository.tags["v1"]
    assert check_v1.main(["v1.0.0"]) == 0
    assert stubs.outputs(tmp_path) == {"sha": OLD, "was": ""}


@pytest.mark.parametrize(
    "listed",
    [
        [],
        [entry("v1.0.0", OLD)],
        [entry("v1.1.0", OTHER)],
        [entry("v1.1.0", NEW, expires_at="2027-02-04T15:00:00+00:00")],
    ],
)
@pytest.mark.parametrize("name", ["production", "dev"])
def test_v1_stays_when_one_portal_does_not_accept_the_commit(
    repository: Repository,
    portals: dict[str, stubs.Portal],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    name: str,
    listed: list[dict[str, Any]],
) -> None:
    accepts(portals[name], *listed)
    assert check_v1.main(["v1.1.0"]) == 1
    assert f"The {name} portal does not accept v1.1.0" in capsys.readouterr().out
    assert stubs.outputs(tmp_path) == {}


@pytest.mark.parametrize(
    "answer", [Answer(503), Answer(404, {"code": "UNAVAILABLE", "detail": "Closed."})]
)
def test_v1_stays_when_a_portal_does_not_say(
    repository: Repository, portals: dict[str, stubs.Portal], answer: Answer
) -> None:
    portals["dev"].answers[ACCEPTED] = [answer]
    assert check_v1.main(["v1.1.0"]) == 1


def test_v1_stays_while_no_portal_is_in_service(
    repository: Repository, portals: dict[str, stubs.Portal]
) -> None:
    for name in portals:
        door.PORTALS[name]["in_service"] = False
    assert check_v1.main(["v1.1.0"]) == 1


def refused(repository: Repository, version: str = "v1.1.0") -> bool:
    return check_v1.main([version]) == 1


def test_v1_names_only_a_full_immutable_release_on_main(
    repository: Repository,
    portals: dict[str, stubs.Portal],
    environ: pytest.MonkeyPatch,
) -> None:
    for changed in ({"immutable": False}, {"draft": True}, {"prerelease": True}):
        repository.releases["v1.1.0"] = release("v1.1.0", **changed)
        assert refused(repository)
    repository.releases["v1.1.0"] = release("v1.1.0")
    for said in ("diverged", None):
        repository.on_main = said
        assert refused(repository)
    repository.on_main = "behind"
    assert not refused(repository)
    for version in ("v1", "v1.1.0-rc.1", "v1.2.0", "v2.0.0", "main", ""):
        assert refused(repository, version)
    assert refused(repository, "v1.0.0")  # v1 names it already.
    environ.setenv("GITHUB_REF", "refs/heads/side")
    assert refused(repository)


def test_the_watch_names_the_portal_it_does_not_ask(
    repository: Repository,
    portals: dict[str, stubs.Portal],
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert watch.main() == 0
    assert "Not asked: next" in capsys.readouterr().out


def watched() -> list[str]:
    return list(watch.problems(GitHub(Budget(60), pull_request=False)))


def test_nothing_is_wrong_with_the_repository_as_it_should_be(
    repository: Repository, portals: dict[str, stubs.Portal]
) -> None:
    assert watched() == []


def test_a_v1_a_portal_refuses_is_found_with_the_other_portal_down(
    repository: Repository, portals: dict[str, stubs.Portal]
) -> None:
    portals["production"].answers[ACCEPTED] = [Answer(503)]
    accepts(portals["dev"], entry("v1.1.0", NEW))
    first, second = watched()
    assert "Could not read the production portal" in first
    assert f"The dev portal does not accept {OLD}" in second


def test_a_release_tag_that_moved_is_found(
    repository: Repository, portals: dict[str, stubs.Portal]
) -> None:
    repository.tags["v1.1.0"] = OTHER
    assert [each.partition(",")[0] for each in watched()] == [
        f"v1.1.0 names {OTHER}"
    ] * 2


@pytest.mark.parametrize(
    ("path", "value", "problem"),
    [
        ("", {"private": True}, "The repository's private is True"),
        ("", {"has_issues": True}, "has_issues"),
        ("private-vulnerability-reporting", {"enabled": False}, "reporting is off"),
        ("rulesets/2", {"rules": [{"type": "update"}]}, "No active ruleset"),
        (
            "rulesets/2",
            {"conditions": {"ref_name": {"include": ["~ALL"], "exclude": ["v1"]}}},
            "No active ruleset",
        ),
        ("environments/v1", {"protection_rules": []}, "v1 does not ask"),
        ("environments/v1", {"can_admins_bypass": True}, "An administrator can pass"),
        ("environments/release", {"deployment_branch_policy": None}, "any branch"),
        (
            "environments/v1/deployment-branch-policies",
            {"branch_policies": [{"name": "main"}, {"name": "x*"}]},
            "main, x*",
        ),
    ],
)
def test_a_changed_setting_is_found(
    repository: Repository,
    portals: dict[str, stubs.Portal],
    path: str,
    value: dict[str, Any],
    problem: str,
) -> None:
    repository.answers[path] |= value
    (found,) = watched()
    assert problem in found


def test_the_rulesets_a_maintainer_imports_are_what_the_watch_wants(
    repository: Repository, portals: dict[str, stubs.Portal]
) -> None:
    main, branches, tags = (
        json.loads((ROOT / f".github/rulesets/{name}.json").read_text())
        for name in ("main", "branches", "tags")
    )
    repository.answers["rules/branches/main"] = main["rules"]
    repository.answers["rulesets/2"] = tags
    assert watched() == []

    assert [each["enforcement"] for each in (main, branches, tags)] == ["active"] * 3
    assert main["bypass_actors"] == branches["bypass_actors"] == []
    assert [each["actor_type"] for each in tags["bypass_actors"]] == ["DeployKey"]


def test_what_is_pushed_after_an_approval_needs_another(
    repository: Repository, portals: dict[str, stubs.Portal]
) -> None:
    rules = repository.answers["rules/branches/main"]
    rules[1] = pull_request(approvals=1, owners=True)
    assert watched() == ["main takes a change pushed after its approval."]
    rules[1] = pull_request(approvals=1, owners=True, last_push=True)
    assert watched() == []


def test_a_ruleset_and_a_review_that_do_not_hold_are_found(
    repository: Repository, portals: dict[str, stubs.Portal]
) -> None:
    repository.answers["rulesets"][1]["enforcement"] = "evaluate"
    rules = repository.answers["environments/release"]["protection_rules"]
    rules[1]["prevent_self_review"] = False
    first, second = watched()
    assert "No active ruleset" in first
    assert "release does not ask for a second person" in second


@pytest.mark.parametrize(
    ("number", "problems"),
    [(1, 3), (2, 1), (3, 1), (4, 1)],
    ids=["reviews", "deletion", "force push", "ci-ok"],
)
def test_a_rule_taken_off_main_is_found(
    repository: Repository,
    portals: dict[str, stubs.Portal],
    number: int,
    problems: int,
) -> None:
    del repository.answers["rules/branches/main"][number]
    assert len(watched()) == problems


def test_a_branch_a_loose_tag_and_a_release_that_can_change_are_found(
    repository: Repository, portals: dict[str, stubs.Portal]
) -> None:
    repository.branches += ["v1"]
    repository.tags["v9"] = OTHER
    repository.releases["v1.0.0"]["immutable"] = False
    assert watched() == [
        "The release v1.0.0 is not immutable.",
        "The tag v9 has no published release.",
        "There is a branch v1. Delete it.",
    ]


@pytest.mark.parametrize(
    "path",
    [
        "",
        "private-vulnerability-reporting",
        "rulesets",
        "rulesets/2",
        "environments/v1",
    ],
)
def test_a_setting_that_cannot_be_read_is_a_problem(
    repository: Repository, portals: dict[str, stubs.Portal], path: str
) -> None:
    del repository.answers[path]
    assert len(watched()) == 1


def test_branches_that_cannot_be_read_are_a_problem(
    repository: Repository, portals: dict[str, stubs.Portal]
) -> None:
    repository.branches = []
    assert watched() == ["GitHub lists no branch main."]
