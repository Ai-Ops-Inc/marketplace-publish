"""Publish a repository's marketplace listings from a run of ``publish.yml``, or check a pull request.

``find`` signs in and plans what the run does for each listing, before anything
is built. ``publish`` signs in again, sends the portal each listing's file and
waits for it to be read. Neither runs anything of the publisher's: the build job
does that, with no way to sign in.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import traceback
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields, replace
from functools import cached_property
from pathlib import Path
from typing import Any

# python3 -I leaves the script's own folder off the path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import files
import plan
import runner
from door import MAX_REQUEST_BYTES, OUTAGES, Budget, Portal, Refused, encoded
from github import GitHub
from plan import Planned

MAX_NOTES_CHARS = 204_800
MAX_VERSION_CHARS = 100
POLL_SECONDS = 10
# A pull request passes whether or not the portal answers, so it does not wait long.
PULL_REQUEST_SECONDS = 120

PUBLISHED, DRAFTED = "PUBLISHED", "DRAFTED"
CHECKED, SKIPPED, FAILED = "CHECKED", "SKIPPED", "FAILED"
_ADDRESS = re.compile(r"[A-Za-z0-9/:.?&=#%~_-]+")


@dataclass
class Result:
    """What the run did for one listing, as ``contract/results.schema.json`` describes it."""

    listing: str
    title: str
    kind: str
    outcome: str = SKIPPED
    version: str = ""
    url: str = ""
    code: str = ""
    message: str = ""
    built: dict[str, str] | None = None

    @classmethod
    def of(cls, entry: Planned) -> Result:
        return cls(entry.slug, entry.title, entry.kind, message=entry.why)


@dataclass
class Upload:
    """A stored file the portal reads, and its last answer about it."""

    entry: Planned
    result: Result
    id: str
    state: dict[str, Any]


class Run:
    """What both jobs start with."""

    def __init__(self, source: Path) -> None:
        self.source = source
        pull_request = runner.env("GITHUB_EVENT_NAME").startswith("pull_request")
        seconds = float(runner.env("MARKETPLACE_BUDGET_SECONDS"))
        if pull_request:
            seconds = min(seconds, PULL_REQUEST_SECONDS)
        self.budget = Budget(seconds)
        self.github = GitHub(self.budget, pull_request)
        self.portal = Portal(
            runner.env("MARKETPLACE_PORTAL"),
            runner.env("MARKETPLACE_ORGANIZATION"),
            self.budget,
        )

    def sign_in(self) -> str:
        """Sign in; or why a pull request passes without it."""
        try:
            self.portal.sign_in()
        except Refused as refusal:
            if not self.github.pull_request:
                raise
            if refusal.code == "NO_ID_TOKEN":
                why = (
                    "GitHub gives a pull request from a fork no token to sign in with, "
                    "so its files are not checked."
                )
                runner.notice(why)
                return why
            if refusal.code not in OUTAGES:
                raise
            why = f"The pull request was not checked. {refusal}"
            runner.warning(f"{why} ({refusal.code})")
            return why
        return ""


# ── Find ───────────────────────────────────────────────────────────────


def find(source: Path) -> int:
    run = Run(source)
    planned: list[Planned] = []
    builds: list[dict[str, Any]] = []
    why = run.sign_in()
    if not why:
        if why := run.portal.skipped:
            runner.notice(why)
        links = list(run.portal.links.values())
        planned, builds = plan.make(links, run.github, run.source)
    for entry in planned:
        say_planned(entry)
    to_publish = any(entry.does != plan.SKIP for entry in planned)
    runner.output("plan", [compact(entry) for entry in planned])
    runner.output("builds", builds)
    runner.output("call", plan.call())
    runner.output("attempt", runner.attempt())
    runner.output("publish", to_publish)
    if not to_publish:
        # The publish job is skipped, so this is the run's answer.
        give(run, [Result.of(entry) for entry in planned], why)
    return 0


def say_planned(entry: Planned) -> None:
    match entry.does:
        case plan.SKIP:
            runner.notice(f"{entry.title}: {entry.why}")
        case plan.REFUSE:
            # The publish job fails for it, and tells the portal.
            runner.log(f"{entry.title}: {entry.why} ({entry.code})")
        case plan.RELEASE_FILE if entry.asset:
            runner.log(f"{entry.title}: takes {entry.asset['name']} from the release.")
        case plan.COMMITTED_FILE:
            runner.log(f"{entry.title}: takes {entry.path} from the repository.")
        case plan.BUILD if entry.built:
            runner.log(f"{entry.title}: builds it with {made_by(entry.built)}.")


def made_by(built: dict[str, str]) -> str:
    return f"builder {built['builder']} for Koios {built['line']}"


def compact(entry: Planned) -> dict[str, Any]:
    """The entry without its defaults, since the whole plan has to fit one variable."""
    return {
        field.name: value
        for field in fields(entry)
        if (value := getattr(entry, field.name)) != field.default
    }


# ── Publish ────────────────────────────────────────────────────────────


class Publisher:
    def __init__(self, run: Run, planned: list[Planned], built: Path) -> None:
        self.portal, self.github, self.source = run.portal, run.github, run.source
        self.budget, self.planned = run.budget, planned
        self.strangers: Refused | None = None
        self.built: dict[str, Path] = {}
        try:
            self.built = files.built(built, {entry.id for entry in planned if entry.id})
        except Refused as refusal:
            self.strangers = refusal
        # Null where the build job was skipped.
        self.told: dict[str, str] = (
            json.loads(runner.env("MARKETPLACE_BUILD_FILES") or "{}") or {}
        )
        self.downloads = Path(tempfile.mkdtemp(dir=runner.env("RUNNER_TEMP") or None))

    def results(self) -> list[Result]:
        """What became of each listing: every file is sent first, and then the portal reads them side by side."""
        results = [Result.of(entry) for entry in self.planned]
        reading: list[Upload] = []
        stopped: Refused | None = None
        for entry, result in zip(self.planned, results, strict=True):
            if entry.does == plan.SKIP:
                continue
            try:
                if stopped:
                    raise stopped
                if upload := self._send(entry, result):
                    reading.append(upload)
            except Refused as refusal:
                self._fail(entry, result, refusal)
                stopped = refusal if refusal.stops_run else None
        self._wait(reading)
        return results

    def _send(self, entry: Planned, result: Result) -> Upload | None:
        """Store the listing's file and have it read, or settle the result without that."""
        link = self.portal.link(entry.link)
        listing, now = link["listing"], link["plan"] or {}
        result.url = listing["url"]
        # The run may be another attempt, after the first one published it.
        if now.get("skip"):
            result.message = now["skip"]
            runner.notice(f"{entry.title}: {result.message}")
            return None
        if refused := now.get("refused"):
            raise Refused(refused["code"], refused["detail"], stops_run=False)
        if entry.does == plan.REFUSE:
            entry = self._looked_again(entry, link)
        if link["publishes"] and not self.budget.left():
            raise Refused(
                "NOT_STORED", "The job's time was up before the file was sent."
            )

        result.built = entry.built
        name, size, path = self._file(entry, listing)
        version, package = files.identity(path) if path else ("", "")
        version = version[:MAX_VERSION_CHARS]
        if not link["publishes"]:
            self._check(result, listing, name, size, version, package)
            return None
        started = self.portal.start(
            entry.link, self._request(entry, link, name, size, version)
        )
        if "url" not in started:
            result.message = started["skipped"]
            runner.notice(f"{entry.title}: {result.message}")
            return None
        if path is None:
            raise too_large(name, listing)
        self.portal.store(entry.link, started, path)
        state = self.portal.finish(entry.link, started["upload"])
        runner.log(f"{entry.title}: sent {name}, which the portal now reads.")
        return Upload(entry, result, started["upload"], state)

    @cached_property
    def _assets(self) -> list[dict[str, Any]] | Refused:
        """The release's files now, or why GitHub did not list them. It is asked once for all the listings."""
        try:
            return self.github.assets()
        except Refused as failure:
            return failure

    def _looked_again(self, entry: Planned, link: dict[str, Any]) -> Planned:
        """A listing Find refused, with the file it has by now.

        Find does not run again with the failed jobs, so this is where a publisher's
        correction to the release is seen.
        """
        if isinstance(self._assets, Refused):
            raise self._assets
        if found := plan.found_file(link, self._assets, self.source):
            return replace(entry, why="", code="", **found)
        why = entry.why
        if (link["plan"] or {}).get("build"):
            why += " Once that is put right, run all jobs again, so the workflow builds the file."
        raise Refused(entry.code, why, stops_run=False)

    def _file(
        self, entry: Planned, listing: dict[str, Any]
    ) -> tuple[str, int, Path | None]:
        """The file's name, size and place; no place for a release's file over the limit, which is not worth fetching."""
        extension = listing["extension"]
        if entry.does == plan.RELEASE_FILE and entry.asset:
            asset, path = entry.asset, None
            if asset["size"] <= listing["max_bytes"]:
                path = self.downloads / f"{asset['id']}{extension}"
                self.github.download(asset, path)
            return asset["name"], asset["size"], path
        if entry.does == plan.COMMITTED_FILE:
            # Find looked at it in the same commit.
            held = self.source / entry.path
            return held.name, held.stat().st_size, held
        if self.strangers:
            raise self.strangers
        folder = self.built.get(entry.id)
        told = self.told.get(f"file_{entry.number}")
        if not folder or not told:
            if runner.env("MARKETPLACE_BUILD_RESULT") != "success":
                raise Refused(
                    "BUILD_FAILED", f"The build failed. Build {entry.title} shows why."
                )
            if not folder:
                raise Refused("BUILD_OUTPUT", "The build left no file.")
            raise Refused(
                "BUILD_OUTPUT",
                f"GitHub passed no hash of the file from Build {entry.title}. Run all jobs again, "
                "and do not call this workflow with secrets: inherit.",
            )
        path = files.only_file(folder, extension)
        if files.hashed(path) != told:
            raise Refused(
                "BUILD_OUTPUT",
                f"{path.name} is not the file that Build {entry.title} made. Another job of "
                "the run left an artifact under the same name.",
            )
        return path.name, path.stat().st_size, path

    def _check(
        self,
        result: Result,
        listing: dict[str, Any],
        name: str,
        size: int,
        version: str,
        package: str,
    ) -> None:
        """What publishing a pull request's file would meet. It uploads nothing."""
        if size > listing["max_bytes"]:
            raise too_large(name, listing)
        if package and listing["package_name"] not in ("", package):
            raise Refused(
                "REFUSED",
                f"{name} is the package {package}, and the listing publishes "
                f"{listing['package_name']}.",
            )
        result.outcome, result.version = CHECKED, version
        result.message = f"{name} is ready to publish."
        if version and version in listing["versions"]:
            result.message = (
                f"{version} is already on the listing. Raise the version before the next "
                "release."
            )
            runner.warning(f"{result.title}: {result.message}")
        else:
            runner.notice(f"{result.title}: {result.message}")

    def _request(
        self, entry: Planned, link: dict[str, Any], name: str, size: int, version: str
    ) -> dict[str, Any]:
        release, folder = self.github.release, link["folder"]
        request = {
            "filename": name,
            "size_bytes": size,
            "version": version,
            "release_notes": "",
            "prerelease": bool(release.get("prerelease")),
            "languages": {} if folder else self.github.languages(),
            "license": files.license_of(self.source, folder),
            "built": entry.built,
            "branch": entry.branch,
            "on_branch": entry.on_branch,
        }
        notes = str(release.get("body") or "")
        request["release_notes"] = fitted(request, notes)
        if len(request["release_notes"]) < len(notes):
            runner.warning(
                f"{entry.title}: the release's notes are longer than the marketplace takes, "
                "and are cut."
            )
        return request

    def _wait(self, reading: list[Upload]) -> None:
        """Ask for each upload until it is settled or the job's time is up."""
        while reading := [upload for upload in reading if not self._settled(upload)]:
            wait = min(
                upload.state["retry_after"] or POLL_SECONDS for upload in reading
            )
            titles = ", ".join(upload.entry.title for upload in reading)
            in_time = self.budget.wait(wait, f"The portal is reading {titles}.")
            reading = [upload for upload in reading if self._asked(upload, in_time)]

    def _asked(self, upload: Upload, in_time: bool) -> bool:
        """Whether the portal said how far it is. Settings show what it makes of a file it holds, so a failure is not reported."""
        try:
            if not in_time:
                raise Refused(
                    "STILL_READING",
                    "The portal is still reading the file. The listing's Settings show the "
                    "outcome.",
                )
            upload.state = self.portal.state(upload.entry.link, upload.id)
        except Refused as refusal:
            failed(upload.result, refusal)
            return False
        return True

    def _settled(self, upload: Upload) -> bool:
        result, state = upload.result, upload.state
        if state["outcome"] is None:
            return False
        if state["outcome"] not in (PUBLISHED, DRAFTED):
            failed(result, Refused(state["refusal_code"], state["refusal_message"]))
            return True
        result.outcome, result.version = state["outcome"], state["version"]
        result.url = state["url"]
        # Blank when another run of the listing has ended since.
        result.message = state["message"] or (
            f"{result.version} is a draft for an admin to publish."
            if result.outcome == DRAFTED
            else f"Published {result.version}."
        )
        runner.notice(f"{result.title}: {result.message} {result.url}")
        return True

    def _fail(self, entry: Planned, result: Result, refusal: Refused) -> None:
        failed(result, refusal)
        link = self.portal.links.get(entry.link)
        if link is None or not link["publishes"]:
            return
        planned = link["plan"] or {}
        portals = [
            planned[key]["code"]
            for key in ("refused", "build_refused")
            if planned.get(key)
        ]
        if refusal.reported or refusal.code in portals:
            try:
                self.portal.report(entry.link, refusal.code)
            except Refused as unreported:
                runner.log(
                    f"{result.title}: the listing's Settings do not show this. {unreported}"
                )


def too_large(name: str, listing: dict[str, Any]) -> Refused:
    most = listing["max_bytes"] // (1024 * 1024)
    return Refused(
        "REFUSED",
        f"{name} is too large. A {listing['extension']} file can be at most {most:,} MB.",
    )


def failed(result: Result, refusal: Refused) -> None:
    result.outcome, result.code = FAILED, refusal.code
    result.message = str(refusal)
    runner.error(f"{result.title}: {coded(refusal)}")


def coded(refusal: Refused) -> str:
    return f"{refusal} ({refusal.code})" if refusal.code else str(refusal)


def fitted(request: dict[str, Any], notes: str) -> str:
    """As much of the notes as the request takes."""
    notes = notes[:MAX_NOTES_CHARS]
    while notes:
        over = len(encoded(request | {"release_notes": notes})) - MAX_REQUEST_BYTES
        if over <= 0:
            break
        # A character takes at most six bytes as JSON.
        notes = notes[: max(0, len(notes) - over // 6 - 1)]
    return notes


def publish(source: Path, built: Path) -> int:
    run = Run(source)
    if not runner.env("MARKETPLACE_PLAN"):
        runner.error(
            "GitHub passed no plan from the Find job, as it does when the plan holds the value "
            "of a secret. Do not call this workflow with secrets: inherit."
        )
        return 1
    planned = [Planned(**entry) for entry in json.loads(runner.env("MARKETPLACE_PLAN"))]
    results = [Result.of(entry) for entry in planned]
    try:
        unchecked = run.sign_in()
    except Refused as refusal:
        for result, entry in zip(results, planned, strict=True):
            if entry.does != plan.SKIP:
                failed(result, refusal)
        give(run, results)
        return 1
    if unchecked:
        for result in results:
            result.message = result.message or unchecked
    else:
        results = Publisher(run, planned, built).results()
    give(run, results)
    return 1 if any(result.outcome == FAILED for result in results) else 0


# ── The run's answer ───────────────────────────────────────────────────


def give(run: Run, results: list[Result], why: str = "") -> None:
    """Write the ``results`` output and the job's summary, which says why there are no results."""
    runner.output(
        "results",
        [
            {
                name: runner.plain(value) if isinstance(value, str) else value
                for name, value in asdict(result).items()
            }
            for result in results
        ],
    )
    heads = ["| Listing | Result | Version | Details |", "| --- | --- | --- | --- |"]
    rows = [_row(run.portal, result) for result in results]
    summarize([*heads, *rows] if rows else [runner.markdown(why)])


def summarize(lines: list[str]) -> None:
    commit = runner.markdown(runner.env("MARKETPLACE_WORKFLOW_SHA")[:7])
    runner.summary(
        "### Ai-OPs Marketplace",
        "",
        *lines,
        "",
        f"Ai-OPs workflow at commit {commit}",
    )


def _row(portal: Portal, result: Result) -> str:
    title, details = runner.markdown(result.title), runner.markdown(result.message)
    if result.url.startswith(f"{portal.url}/") and _ADDRESS.fullmatch(result.url):
        title = f"[{title}](<{result.url}>)"
    if result.built and result.outcome != FAILED:
        details += " " + runner.markdown(f"Built with {made_by(result.built)}.")
    if result.code:
        details += " " + runner.markdown(result.code)
    version, outcome = runner.markdown(result.version), result.outcome.capitalize()
    return f"| {title} | {outcome} | {version} | {details} |"


def guarded(job: Callable[[], int]) -> int:
    """The job's exit code, with nothing it raised printed as it came."""
    try:
        return job()
    except Refused as refusal:
        # It is of the whole run, so there is no listing to name it on.
        runner.error(coded(refusal))
        summarize([runner.markdown(coded(refusal))])
    except Exception as failure:
        for line in traceback.format_exc().splitlines():
            runner.log(line)
        runner.error(f"The workflow's own script failed ({type(failure).__name__}).")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    jobs = parser.add_subparsers(dest="job", required=True)
    for name in ("find", "publish"):
        job = jobs.add_parser(name)
        job.add_argument("--source", type=Path, required=True)
        if name == "publish":
            job.add_argument("--built", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.job == "find":
        return guarded(lambda: find(args.source))
    return guarded(lambda: publish(args.source, args.built))


if __name__ == "__main__":
    sys.exit(main())
