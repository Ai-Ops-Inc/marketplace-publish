"""What the run does for each listing: publish the release's file, one the repository holds, or one it builds."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import files
import runner
from door import Refused
from github import GitHub

LINES = Path(__file__).resolve().parent.parent / "locks" / "lines.json"
# Kinds nothing builds, whose file a repository may hold.
COMMITTED = ("ONNX", "SYMBOL_PACK")
_NAMED_VERSION = re.compile(r"v?\d+\.\d+\.\d+.*")
# How long, in all, Find waits for a file that is still uploading to the release.
UPLOAD_SECONDS, UPLOAD_WAITS = 15, 16

SKIP, REFUSE = "SKIP", "REFUSE"
RELEASE_FILE, COMMITTED_FILE, BUILD = "RELEASE_FILE", "COMMITTED_FILE", "BUILD"
# As many as the build job of publish.yml has outputs, which GitHub takes no list for.
MAX_BUILDS = 50


@dataclass(frozen=True)
class Planned:
    """One listing of the plan, as Find passes it to Publish. It carries no grant."""

    link: str
    slug: str
    title: str
    kind: str
    does: str
    # Why it is skipped or refused, and a refusal's code.
    why: str = ""
    code: str = ""
    # The release's file as GitHub lists it, or the repository's by its path.
    asset: dict[str, Any] | None = None
    path: str = ""
    # The build's id, which names its artifact, its number, which names its hash, and what built it.
    id: str = ""
    number: int = 0
    built: dict[str, str] | None = None
    # The link's branch, and whether the run's commit is on it.
    branch: str = ""
    on_branch: bool | None = None


def _left_out(link: dict[str, Any]) -> bool:
    return bool(link["plan"]["skip"] or link["plan"]["refused"])


def one_per_listing(
    links: list[dict[str, Any]], github: GitHub
) -> list[tuple[dict[str, Any], bool | None]]:
    """The link each listing publishes through, and whether its branch holds the run's commit.

    The rule for several links to one listing is on ``Plan.branch`` in the
    door's contract.
    """
    commits_after = cache(github.commits_after)
    listings: dict[str, list[dict[str, Any]]] = {}
    for link in links:
        listings.setdefault(link["listing"]["slug"], []).append(link)
    chosen: list[tuple[dict[str, Any], bool | None]] = []
    for group in listings.values():
        rest = [link for link in group if not _left_out(link)] or group
        if github.pull_request or all(link["plan"]["skip"] for link in rest):
            chosen.append((rest[0], None))
            continue
        after = [commits_after(link["plan"]["branch"]) for link in rest]
        holding = [n for n in after if n is not None and n >= 0]
        at = after.index(min(holding)) if holding else 0
        count = after[at]
        chosen.append((rest[at], None if count is None else count >= 0))
        if len(group) > 1:
            runner.log(
                f"{rest[at]['listing']['title']}: publishes through its link to "
                f"{rest[at]['plan']['branch']}."
            )
    return chosen


def _named(name: str, keys: list[str], extension: str) -> bool:
    stem = name[: -len(extension)]
    return any(
        stem == key
        or (
            stem.startswith(f"{key}-")
            and _NAMED_VERSION.fullmatch(stem[len(key) + 1 :]) is not None
        )
        for key in keys
    )


def still_uploading(link: dict[str, Any], assets: list[dict[str, Any]]) -> str:
    """The name of the listing's file while GitHub is still receiving it; blank when a whole file is taken in its place, or there is none."""
    extension = link["listing"]["extension"]
    fitting = [a for a in assets if a["name"].lower().endswith(extension)]
    named = [a for a in fitting if _named(a["name"], link["keys"], extension)]
    may_be = named or (fitting if link["siblings"] == 1 else [])
    late = [a["name"] for a in may_be if a["state"] != "uploaded"]
    return late[0] if late and len(late) == len(may_be) else ""


def release_assets(links: list[dict[str, Any]], github: GitHub) -> list[dict[str, Any]]:
    """The release's files, once GitHub has the whole of each a listing may take, or was given the time for it."""
    waits = UPLOAD_WAITS
    while True:
        assets = github.assets()
        late = {still_uploading(link, assets) for link in links if not _left_out(link)}
        names = ", ".join(sorted(late - {""}))
        why = f"{names} is still uploading to the release."
        if not (names and waits and github.budget.wait(UPLOAD_SECONDS, why)):
            return assets
        waits -= 1


def release_file(
    link: dict[str, Any], assets: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The release's file for the listing, by the rule on ``Linked.keys`` in the door's contract."""
    title, extension = link["listing"]["title"], link["listing"]["extension"]
    if late := still_uploading(link, assets):
        raise Refused(
            "RELEASE_FILE_UNREADABLE",
            f"{late} is still uploading to the release. Run all jobs again when it has ended. "
            "If it stopped, delete the file from the release and attach it again first.",
        )
    fitting = [
        a
        for a in assets
        if a["state"] == "uploaded" and a["name"].lower().endswith(extension)
    ]
    named = [a for a in fitting if _named(a["name"], link["keys"], extension)]
    names = ", ".join(sorted(a["name"] for a in named))
    if len(named) > 1:
        raise Refused(
            "SEVERAL_RELEASE_FILES",
            f"The release carries {names}. Attach one {extension} file for {title}.",
        )
    if named:
        return named[0]
    pattern = f"{link['keys'][0]}-<version>{extension}"
    if link["siblings"] == 1 and len(fitting) > 1:
        raise Refused(
            "SEVERAL_RELEASE_FILES",
            f"The release carries {len(fitting)} {extension} files and none is named {pattern}.",
        )
    if link["siblings"] == 1 and fitting:
        return fitting[0]
    if fitting:
        runner.log(f"{title}: the release carries no file named {pattern}.")
    return None


def committed_file(link: dict[str, Any], source: Path) -> str:
    """The model or symbol pack in the listing's folder, by its path in the repository; blank when there is not one."""
    title, extension = link["listing"]["title"], link["listing"]["extension"]
    if link["listing"]["kind"] not in COMMITTED:
        return ""
    found = files.committed(source, link["folder"], extension)
    if len(found) > 1:
        runner.log(
            f"{title}: its folder holds {len(found)} {extension} files, not one."
        )
    if len(found) != 1:
        return ""
    if files.is_lfs_pointer(source / found[0]):
        runner.warning(
            f"{title}: {found[0]} is kept in Git LFS, which this workflow does not fetch. "
            "Attach the file to the release."
        )
        return ""
    return found[0]


def found_file(
    link: dict[str, Any], assets: list[dict[str, Any]], source: Path
) -> dict[str, Any] | None:
    """What ``Planned`` says of a file nothing has to build: the release's, or the one the repository holds."""
    if asset := release_file(link, assets):
        kept = ("id", "name", "size", "digest")
        return {"does": RELEASE_FILE, "asset": {k: asset.get(k) for k in kept}}
    if path := committed_file(link, source):
        return {"does": COMMITTED_FILE, "path": path}
    return None


def check_locked(build: dict[str, Any], kind: str) -> None:
    """Refuse a build this commit does not hold the lock of. The portal and the commit then disagree, so the run stops."""
    lines = json.loads(LINES.read_text(encoding="utf-8"))["lines"]
    line = lines.get(build["line"])
    what = f"builder {build['builder']} for Koios {build['line']}"
    if line is None or kind not in line["kinds"] or line["python"] != build["python"]:
        raise Refused(
            "LINE_NOT_BUILT",
            f"The portal asks for {what}, which this commit of the workflow does not build a "
            f"{kind} with.",
            stops_run=True,
        )
    if line["builders"].get(build["builder"]) != build["lock_sha256"]:
        raise Refused(
            "BUILDER_NOT_LOCKED",
            f"The portal asks for {what} by a lock that this commit of the workflow does not hold.",
            stops_run=True,
        )


def _portals(refusal: dict[str, Any]) -> Refused:
    """A refusal of the portal's plan, which is of one listing whatever its code."""
    return Refused(refusal["code"], refusal["detail"], stops_run=False)


def call() -> str:
    """Tells this call of the workflow from another in the same run, which is for another organization or portal."""
    given = "/".join(
        runner.env(f"MARKETPLACE_{name}") for name in ("PORTAL", "ORGANIZATION")
    )
    return hashlib.sha256(given.encode()).hexdigest()[:8]


def build_entry(link: dict[str, Any], number: int, source: Path) -> dict[str, Any]:
    """The listing's entry in the build job's matrix."""
    listing, build, folder = link["listing"], link["plan"]["build"], link["folder"]
    check_locked(build, listing["kind"])
    found = files.inside(source, folder)
    if found is None or not found.is_dir():
        raise Refused(
            "NO_FOLDER",
            f"The repository has no folder {folder} at this commit, or reaches it by a "
            "symbolic link, which this workflow does not follow.",
        )
    slug = re.sub(r"[^A-Za-z0-9]+", "-", listing["slug"])[:60]
    return {
        # The attempt too: a run keeps the artifacts of its earlier ones.
        "id": f"{call()}-{runner.attempt()}-{number}-{slug}",
        "number": number,
        "title": runner.plain(listing["title"], 100),
        "kind": listing["kind"].lower(),
        "extension": listing["extension"],
        "folder": folder,
        "line": build["line"],
        "builder": build["builder"],
        "python": build["python"],
        "name": build["name"],
        "stack_platforms": " ".join(build["stack_platforms"]),
    }


def make(
    links: list[dict[str, Any]], github: GitHub, source: Path
) -> tuple[list[Planned], list[dict[str, Any]]]:
    """The plan, and the build job's matrix. Refused only when the whole run is."""
    if any(link["plan"] is None for link in links):
        raise Refused(
            "WORKFLOW_NOT_ACCEPTED",
            "The portal does not know this run as one of the Ai-OPs workflow. Call "
            "Ai-Ops-Inc/marketplace-publish itself, not a copy.",
        )
    unlisted: Refused | None = None
    assets: list[dict[str, Any]] = []
    try:
        assets = release_assets(links, github)
    except Refused as failure:
        unlisted = failure

    builds: list[dict[str, Any]] = []

    def decided(link: dict[str, Any]) -> dict[str, Any]:
        plan = link["plan"]
        if plan["skip"]:
            return {"does": SKIP, "why": plan["skip"]}
        if plan["refused"]:
            raise _portals(plan["refused"])
        if unlisted:
            raise unlisted
        if found := found_file(link, assets, source):
            return found
        if plan["build"] and len(builds) < MAX_BUILDS:
            build = build_entry(link, len(builds) + 1, source)
            builds.append(build)
            made_by = {key: build[key] for key in ("line", "builder")}
            named = {key: build[key] for key in ("id", "number")}
            return {"does": BUILD, "built": made_by, **named}
        past = f"A run builds {MAX_BUILDS} listings at most, and this one is past them."
        if github.pull_request:
            why = "This workflow does not build it, so a pull request has no file to check."
            return {"does": SKIP, "why": past if plan["build"] else why}
        if plan["build"]:
            raise Refused(
                "BUILD_OUTPUT", f"{past} The others have to be published first."
            )
        raise _portals(plan["build_refused"])

    planned: list[Planned] = []
    for link, on_branch in one_per_listing(links, github):
        listing = link["listing"]
        does: dict[str, Any]
        try:
            does = decided(link)
        except Refused as refusal:
            if refusal.stops_run:
                raise
            does = {"does": REFUSE, "why": str(refusal), "code": refusal.code}
        planned.append(
            Planned(
                link=link["link"],
                slug=listing["slug"],
                title=runner.plain(listing["title"], 100),
                kind=listing["kind"],
                branch=link["plan"]["branch"],
                on_branch=on_branch,
                **does,
            )
        )
    return planned, builds
