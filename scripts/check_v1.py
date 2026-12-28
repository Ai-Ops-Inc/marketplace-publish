"""Say whether v1 may name a release, before move-v1.yml moves it there.

    check_v1.py v1.2.0

Every publisher's run takes v1 as it is, and a portal refuses a run at a commit it
has not accepted. So v1 names only a full, immutable release from main that every
portal in service accepts with no end date. An earlier release may be named again,
which is how a bad one is taken back.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator

import runner
from door import PORTALS, Budget, Portal, Refused, repeated
from github import TRIES, GitHub

V1 = "v1"
WEB = "https://github.com/Ai-Ops-Inc/marketplace-publish"
WAIT_SECONDS = 180
_RELEASE = re.compile(r"v1\.(0|[1-9]\d*)\.(0|[1-9]\d*)")


def in_service() -> list[str]:
    return [name for name, portal in PORTALS.items() if portal["in_service"]]


def not_asked() -> str:
    """Which portals nothing here asks, so a portal that has opened is not passed over unseen; blank when each is asked."""
    left_out = ", ".join(sorted(PORTALS.keys() - set(in_service())))
    return (
        f"Not asked: {left_out}, which contract/portals.json says is not in service."
        if left_out
        else ""
    )


def accepted_by(name: str, budget: Budget) -> dict[str, str]:
    """The commit of each release the portal accepts with no end date, by its tag."""
    portal = Portal(name, "", budget)
    answer = repeated(budget, lambda: portal.ask("GET", "workflow-releases"), TRIES)
    return {
        release["tag"]: release["sha"]
        for release in answer["releases"]
        if release["expires_at"] is None
    }


def tags(github: GitHub) -> dict[str, str]:
    """Every tag that starts with v, and what it names: a commit, as the workflows make them."""
    found = github.get("git/matching-refs/tags/v") or []
    return {
        ref["ref"].removeprefix("refs/tags/"): ref["object"]["sha"] for ref in found
    }


def problems(github: GitHub, version: str, named: dict[str, str]) -> Iterator[str]:
    """Why v1 may not name the release."""
    sha, release = named.get(version, ""), github.get(f"releases/tags/{version}")
    if not sha or release is None:
        yield f"There is no published release {version} with its tag."
        return
    if sha == named.get(V1):
        yield f"v1 already names {version}."
    if release["draft"] or release["prerelease"]:
        yield f"{version} is a draft or a pre-release."
    if not release.get("immutable"):
        yield f"{version} is not an immutable release."
    after = github.commits_after("main", sha)
    if after is None or after < 0:
        yield f"GitHub does not say that {version} is on main."
    portals = in_service()
    if not portals:
        yield "contract/portals.json has no portal in service."
    for name in portals:
        if accepted_by(name, github.budget).get(version) != sha:
            yield (
                f"The {name} portal does not accept {version} at {sha}. Accept it on "
                "Staff › Moderation › Workflows first."
            )


def main(argv: list[str]) -> int:
    (version,) = argv
    if runner.env("GITHUB_REF") != "refs/heads/main":
        found = ["Run it from main."]
    elif not _RELEASE.fullmatch(version):
        found = [f"{runner.plain(version)} is not a full release, such as v1.2.0."]
    else:
        github = GitHub(Budget(WAIT_SECONDS), pull_request=False)
        try:
            named = tags(github)
            found = list(problems(github, version, named))
        except Refused as refusal:
            found = [str(refusal)]
    for problem in found:
        runner.error(problem)
    if found:
        return 1
    sha, was = named[version], named.get(V1, "")
    runner.output("sha", sha)
    runner.output("was", was)
    runner.log(not_asked() or "Every portal was asked.")
    changes = f"{WEB}/compare/{was}...{sha}" if was else f"{WEB}/commits/{sha}"
    runner.summary(
        f"v1 can name **{version}**, `{sha}`: accepted on {', '.join(in_service())}.",
        not_asked(),
        "",
        f"[What changes for publishers]({changes})",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
