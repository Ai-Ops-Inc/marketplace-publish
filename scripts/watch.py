"""Check each day what publishers trust this repository for and no pull request guards.

    watch.py

v1 is a tag that moves, the releases and the settings are changed on GitHub, and what
a portal accepts is the portal's. Every check runs, and what cannot be read is a
problem like any other. A workflow cannot read whether immutable releases are on,
which actions are allowed or who may bypass a ruleset: CONTRIBUTING.md lists those.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from functools import partial

import runner
from check_v1 import V1, accepted_by, in_service, not_asked, tags
from door import Budget, Refused
from github import GitHub

WAIT_SECONDS = 600
ENVIRONMENTS = ("release", "v1")
# A pull request comes from a fork, so these are the only branches there are.
MAIN, MADE_BY_GITHUB = "main", ("dependabot/", "gh-readonly-queue/")
TAGS = {"~ALL", "refs/tags/v*"}


def accepts(portal: str, github: GitHub) -> Iterator[str]:
    named, accepted = tags(github), accepted_by(portal, github.budget)
    if V1 in named and named[V1] not in accepted.values():
        yield (
            f"The {portal} portal does not accept {named[V1]}, which v1 names, so it "
            "refuses every run. Accept the commit, or move v1 to a release it accepts."
        )
    for tag, sha in accepted.items():
        if named.get(tag) != sha:
            yield (
                f"{tag} names {named.get(tag, 'nothing')}, and the {portal} portal "
                f"accepted it at {sha}."
            )


def releases(github: GitHub) -> Iterator[str]:
    published = {release["tag_name"]: release for release in github.every("releases")}
    for tag, release in published.items():
        if not release.get("immutable"):
            yield f"The release {tag} is not immutable."
    for tag in tags(github).keys() - published.keys() - {V1}:
        yield f"The tag {tag} has no published release."


def branches(github: GitHub) -> Iterator[str]:
    names = {branch["name"] for branch in github.every("branches")}
    if MAIN not in names:
        yield f"GitHub lists no branch {MAIN}."
    for name in sorted(names - {MAIN}):
        if not name.startswith(MADE_BY_GITHUB):
            yield f"There is a branch {name}. Delete it."


def repository(github: GitHub) -> Iterator[str]:
    found = github.get()
    wanted = {
        "default_branch": MAIN,
        "archived": False,
        "has_issues": False,
        "has_wiki": False,
        "has_discussions": False,
    }
    if V1 in tags(github):
        # A run in a publisher's repository cannot read a private one.
        wanted["private"] = False
    for name, value in wanted.items():
        if found[name] != value:
            yield f"The repository's {name} is {found[name]}, not {value}."
    if not github.get("private-vulnerability-reporting")["enabled"]:
        yield "Private vulnerability reporting is off."


def main_rules(github: GitHub) -> Iterator[str]:
    """Several rulesets can hold for a branch, and the strictest of each rule counts."""
    rules: dict[str, list[dict]] = {}
    for rule in github.every(f"rules/branches/{MAIN}"):
        rules.setdefault(rule["type"], []).append(rule.get("parameters", {}))
    reviews = rules.get("pull_request", [])
    if not any(rule["required_approving_review_count"] for rule in reviews):
        yield "main takes a change that nobody approved."
    if not any(rule["require_code_owner_review"] for rule in reviews):
        yield "main takes a change that no code owner approved."
    # Either one asks again for what is pushed after an approval.
    if not any(
        rule["dismiss_stale_reviews_on_push"] or rule["require_last_push_approval"]
        for rule in reviews
    ):
        yield "main takes a change pushed after its approval."
    required = [
        check["context"]
        for rule in rules.get("required_status_checks", [])
        for check in rule["required_status_checks"]
    ]
    if "ci-ok" not in required:
        yield "main does not require ci-ok."
    for kind, means in {
        "deletion": "be deleted",
        "non_fast_forward": "be force-pushed",
    }.items():
        if kind not in rules:
            yield f"main can {means}."


def tag_rules(github: GitHub) -> Iterator[str]:
    for listed in github.every("rulesets"):
        if listed["target"] != "tag" or listed["enforcement"] != "active":
            continue
        ruleset = github.get(f"rulesets/{listed['id']}")
        names = ruleset["conditions"]["ref_name"]
        kinds = {rule["type"] for rule in ruleset["rules"]}
        if (
            TAGS & set(names["include"])
            and not names["exclude"]
            and {"creation", "update", "deletion"} <= kinds
        ):
            return
    yield "No active ruleset limits who creates, moves and deletes v* tags."


def environments(github: GitHub) -> Iterator[str]:
    for name in ENVIRONMENTS:
        found = github.get(f"environments/{name}")
        reviews = [
            rule
            for rule in found["protection_rules"]
            if rule["type"] == "required_reviewers"
        ]
        if not any(
            rule["reviewers"] and rule["prevent_self_review"] for rule in reviews
        ):
            yield f"The environment {name} does not ask for a second person's approval."
        # GitHub does not document the field, so a missing one is left to CONTRIBUTING.md.
        if found.get("can_admins_bypass"):
            yield f"An administrator can pass the environment {name} without an approval."
        policy = found["deployment_branch_policy"] or {}
        if policy.get("custom_branch_policies"):
            path = f"environments/{name}/deployment-branch-policies"
            allowed = {each["name"] for each in github.get(path)["branch_policies"]}
        else:
            allowed = {MAIN} if policy.get("protected_branches") else {"any branch"}
        if allowed != {MAIN}:
            yield f"The environment {name} takes {', '.join(sorted(allowed))}, not main alone."


CHECKS: dict[str, Callable[[GitHub], Iterator[str]]] = {
    "the releases": releases,
    "the branches": branches,
    "the repository's settings": repository,
    "the rules for main": main_rules,
    "the rules for tags": tag_rules,
    "the environments": environments,
}


def checks() -> dict[str, Callable[[GitHub], Iterator[str]]]:
    portals = {f"the {name} portal": partial(accepts, name) for name in in_service()}
    return portals | CHECKS


def problems(github: GitHub) -> Iterator[str]:
    for what, check in checks().items():
        try:
            yield from check(github)
        except Refused as refusal:
            yield f"Could not read {what}: {refusal}"
        except (KeyError, TypeError) as missing:
            # GitHub leaves out what the token may not read.
            yield f"Could not read {what}: GitHub did not say all of it ({missing!r})."


def main() -> int:
    found = list(problems(GitHub(Budget(WAIT_SECONDS), pull_request=False)))
    for problem in found:
        runner.error(problem)
        runner.summary(f"- {runner.markdown(problem)}")
    if not found:
        print(f"Nothing is wrong with {', '.join(checks())}.")
    if skipped := not_asked():
        runner.log(skipped)
        runner.summary("", skipped)
    return bool(found)


if __name__ == "__main__":
    sys.exit(main())
