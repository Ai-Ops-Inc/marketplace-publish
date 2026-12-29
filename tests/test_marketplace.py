"""A run of Find and Publish on the portal's recorded answers: what is sent, and what the publisher reads."""

from __future__ import annotations

import json
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import door
import files
import marketplace
import plan
import pytest
from conftest import Clock
from shapes import misfits
from stubs import CONTRACT, RUN_TOKEN, Answer, GitHub, Portal, outputs

DOOR = json.loads((CONTRACT / "door.schema.json").read_text(encoding="utf-8"))
RESULTS = json.loads((CONTRACT / "results.schema.json").read_text(encoding="utf-8"))
SIGN_IN, START = "POST token", "POST uploads"
FINISH, STATE = "POST uploads/{upload}/finish", "GET uploads/{upload}"
FAILURES = "POST failures"
HOSTILE = "x\n::error::y ##[group]\u202e<img src=z>|[l](https://evil.test)`@ops"


@dataclass
class Job:
    code: int
    outputs: dict[str, Any]
    log: str
    summary: str

    @property
    def results(self) -> dict[str, dict[str, Any]]:
        return {result["title"]: result for result in self.outputs["results"]}


type Runs = Callable[..., Job]


@pytest.fixture
def job(
    environ: pytest.MonkeyPatch,
    clock: Clock,
    portal: Portal,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> Runs:
    """Runs one job, and checks what every one of them owes."""
    source = tmp_path / "source"
    (source / "field_tools").mkdir(parents=True)
    lines = {
        "python": "3.12",
        "builders": {"1.3.4": "c4" * 32},
        "kinds": ["KCL", "KPS"],
    }
    (tmp_path / "lines.json").write_text(json.dumps({"lines": {"1.x": lines}}))
    environ.setattr(plan, "LINES", tmp_path / "lines.json")

    def run(name: str, *args: str) -> Job:
        for written in ("output", "summary.md"):
            (tmp_path / written).unlink(missing_ok=True)
        capsys.readouterr()
        code = marketplace.main([name, "--source", str(source), *args])
        summary = tmp_path / "summary.md"
        done = Job(
            code,
            outputs(tmp_path),
            capsys.readouterr().out,
            summary.read_text(encoding="utf-8") if summary.exists() else "",
        )
        for asked in portal.asked:
            shape = DOOR["endpoints"].get(portal.call(asked), {}).get("request")
            if shape:
                assert not misfits(asked.sent, DOOR["requests"][shape], DOOR)
        assert not misfits(done.outputs.get("results", []), RESULTS, RESULTS)
        told = [
            line
            for line in done.log.splitlines()
            if not line.startswith("::add-mask::")
        ]
        secret = [RUN_TOKEN, "request-token", "run-token-", "grant-", "/uploads/0000"]
        shown = "\n".join([*told, json.dumps(done.outputs), done.summary])
        assert not [part for part in secret if part in shown]
        return done

    return run


@pytest.fixture
def built(tmp_path: Path) -> Callable[..., list[str]]:
    """Leaves what a build did, by its id, and gives Publish's argument for it."""

    def leave(left: dict[str, str]) -> list[str]:
        root = tmp_path / "built"
        for id, name in left.items():
            folder = root / id if len(left) == 1 else root / f"marketplace-{id}" / id
            folder.mkdir(parents=True)
            library = {"library": {"name": "energy-library", "version": "2.2.0"}}
            with zipfile.ZipFile(folder / name, "w") as archive:
                archive.writestr("manifest.json", json.dumps(library))
        return ["--built", str(root)]

    return leave


@pytest.fixture
def then_publish(
    job: Runs, environ: pytest.MonkeyPatch, built: Callable[..., list[str]]
) -> Callable[..., Job]:
    """Publish, after the job that gave the plan and what its builds left."""

    def run(
        found: Job,
        left: dict[str, str] | None = None,
        builds: str = "success",
        told: Callable[[str], dict[str, str]] | None = None,
    ) -> Job:
        environ.setenv("MARKETPLACE_PLAN", json.dumps(found.outputs["plan"]))
        environ.setenv("MARKETPLACE_BUILD_RESULT", builds)
        arguments = built(left or {})
        # What each build says of its file, by the number in its id.
        said = {
            f"file_{path.parent.name.split('-')[2]}": files.hashed(path)
            for path in Path(arguments[-1]).rglob("*.*")
        }
        environ.setenv(
            "MARKETPLACE_BUILD_FILES",
            json.dumps(told(said["file_1"]) if told else said),
        )
        return job("publish", *arguments)

    return run


LIBRARY = {"8ea3006c-2-1-energy-library": "energy_library-2.2.0.kcl"}


def one(portal: Portal, recording: str = "release") -> dict[str, Any]:
    """Sign in to the recording's first link alone; the link, to change."""
    answer = portal.says(recording)
    del answer["links"][1:]
    return answer["links"][0]


def test_a_built_library_is_sent_and_published(
    job: Runs, then_publish: Callable[..., Job], portal: Portal, tmp_path: Path
) -> None:
    (tmp_path / "source" / "LICENSE").write_text("Apache")
    one(portal)
    found = job("find")
    assert (found.code, found.outputs["publish"]) == (0, True)
    assert "results" not in found.outputs

    page = f"{portal.url}/marketplace/northfield/energy-library"
    portal.says("upload-started", "upload-reading", "upload-published")["url"] = page
    portal.says("upload-reading", call=FINISH)
    done = then_publish(found, LIBRARY)

    file = (
        tmp_path
        / "built"
        / "8ea3006c-2-1-energy-library"
        / LIBRARY["8ea3006c-2-1-energy-library"]
    )
    assert portal.stored == [file.read_bytes()]
    (started,) = portal.sent(START)
    assert started.sent == {
        "filename": "energy_library-2.2.0.kcl",
        "size_bytes": file.stat().st_size,
        "version": "2.2.0",
        "release_notes": "What changed.",
        "prerelease": False,
        "languages": {"Python": 2048},
        "license": {"path": "LICENSE", "text": "Apache"},
        "built": {"line": "1.x", "builder": "1.3.4"},
        "branch": "main",
        "on_branch": True,
    }
    assert done.code == 0
    assert f"| [Energy library](<{page}>) | Published | 1\\.5\\.0 |" in done.summary
    assert done.results["Energy library"] == {
        "listing": "energy-library",
        "title": "Energy library",
        "kind": "KCL",
        "outcome": "PUBLISHED",
        "version": "1.5.0",
        "url": page,
        "code": "",
        "message": "Published 1.5.0.",
        "built": {"line": "1.x", "builder": "1.3.4"},
    }


@pytest.mark.parametrize(
    ("builds", "told", "code", "why"),
    [
        (
            "success",
            lambda line: {"file_1": "0" * 64 + line[64:]},
            "BUILD_OUTPUT",
            "is not the file that Build Energy library made",
        ),
        (
            "success",
            lambda line: {"file_1": line.replace("2.2.0", "9.9.9")},
            "BUILD_OUTPUT",
            "is not the file that Build Energy library made",
        ),
        # Another listing's build made it.
        (
            "success",
            lambda line: {"file_2": line},
            "BUILD_OUTPUT",
            "GitHub passed no hash of the file from Build Energy library",
        ),
        ("failure", lambda line: {}, "BUILD_FAILED", "Build Energy library shows why"),
    ],
    ids=["other-bytes", "other-name", "other-build", "failed-build"],
)
def test_a_file_that_the_listing_s_own_build_did_not_make_is_not_sent(
    job: Runs,
    then_publish: Callable[..., Job],
    portal: Portal,
    builds: str,
    told: Callable[[str], dict[str, str]],
    code: str,
    why: str,
) -> None:
    one(portal)
    found = job("find")
    portal.says("failure-recorded")
    done = then_publish(found, LIBRARY, builds, told)
    result = done.results["Energy library"]
    assert (done.code, result["outcome"], result["code"]) == (1, "FAILED", code)
    assert why in result["message"]
    assert (portal.sent(START), portal.stored) == ([], [])


def test_a_model_in_the_listing_s_folder_is_published(
    job: Runs, then_publish: Callable[..., Job], portal: Portal, tmp_path: Path
) -> None:
    (tmp_path / "source" / "line_speed").mkdir()
    (tmp_path / "source" / "line_speed" / "line.onnx").write_bytes(b"model")
    links = portal.says("release")["links"]
    links[:] = [link for link in links if link["listing"]["kind"] == "ONNX"][:1]
    found = job("find")
    portal.says("upload-started", "upload-published")
    portal.says("upload-reading", call=FINISH)
    done = then_publish(found)
    assert (done.code, done.results["Line speed"]["outcome"]) == (0, "PUBLISHED")
    assert portal.stored == [b"model"]
    (started,) = portal.sent(START)
    assert (started.sent["filename"], started.sent["built"]) == ("line.onnx", None)


@pytest.mark.parametrize("answer", ["refuses", "takes"])
def test_a_release_s_file_over_the_limit_is_neither_fetched_nor_sent(
    job: Runs,
    then_publish: Callable[..., Job],
    portal: Portal,
    github: GitHub,
    answer: str,
) -> None:
    one(portal)["listing"]["max_bytes"] = 4
    github.attach("energy_library-2.2.0.kcl", b"library")
    found = job("find")
    if answer == "refuses":
        large = {"code": "REFUSED", "detail": "Too large.", "retry_after": None}
        portal.gives(START, Answer(400, large))
    else:
        portal.says("upload-started")
    done = then_publish(found)
    assert (done.code, done.results["Energy library"]["code"]) == (1, "REFUSED")
    assert "large" in done.results["Energy library"]["message"]
    assert (portal.stored, github.asked_for("/releases/assets/")) == ([], [])


def attached(github: GitHub) -> None:
    github.attach("bacnet-ip-2.2.0.kpl", b"package")


def cleared(github: GitHub) -> None:
    del github.assets[0]


@pytest.mark.parametrize(
    ("carries", "answers", "correct", "code"),
    [
        ([], [], attached, "NO_RELEASE_FILE"),
        (
            ["bacnet-ip-2.2.0.kpl", "bacnet-ip.kpl"],
            [],
            cleared,
            "SEVERAL_RELEASE_FILES",
        ),
        (["bacnet-ip.kpl"], [Answer(500)] * 10, None, "RELEASE_FILE_UNREADABLE"),
    ],
)
def test_the_failed_jobs_run_again_see_what_was_corrected_on_the_release(
    job: Runs,
    then_publish: Callable[..., Job],
    portal: Portal,
    github: GitHub,
    carries: list[str],
    answers: list[Answer],
    correct: Callable[[GitHub], None] | None,
    code: str,
) -> None:
    links = portal.says("release")["links"]
    links[:] = [link for link in links if link["listing"]["kind"] == "KPL"]
    for name in carries:
        github.attach(name, b"package")
    github.next["/assets"] = answers
    found = job("find")
    portal.says("failure-recorded", "upload-started", "upload-published")
    portal.says("upload-reading", call=FINISH)
    first = then_publish(found)
    assert (first.code, first.results["BACnet/IP"]["code"]) == (1, code)

    if correct:
        correct(github)
    done = then_publish(found)
    assert (done.code, done.results["BACnet/IP"]["outcome"]) == (0, "PUBLISHED")
    assert portal.stored == [b"package"]


def test_a_listing_that_can_be_built_by_now_needs_every_job_again(
    job: Runs, then_publish: Callable[..., Job], portal: Portal
) -> None:
    build = one(portal)["plan"].pop("build")
    link = portal.answers[SIGN_IN][0].body["links"][0]
    refusal = {"code": "LINE_NOT_BUILT", "detail": "Not for 2.x.", "retry_after": None}
    link["plan"] |= {"build": None, "build_refused": refusal}
    found = job("find")
    portal.says("failure-recorded")
    assert "run all jobs" not in then_publish(found).log
    link["plan"] |= {"build": build, "build_refused": None}
    result = then_publish(found).results["Energy library"]
    assert result["code"] == "LINE_NOT_BUILT"
    assert "run all jobs again" in result["message"]


def test_a_link_that_changed_during_the_build_fails_the_listing_alone(
    job: Runs, then_publish: Callable[..., Job], portal: Portal
) -> None:
    one(portal)
    found = job("find")
    portal.says("plan-changed")
    done = then_publish(found, LIBRARY)
    result = done.results["Energy library"]
    assert (done.code, result["code"]) == (1, "PLAN_CHANGED")
    # The portal has it on the listing already.
    assert (portal.stored, portal.sent(FAILURES)) == ([], [])


def test_storage_that_hangs_leaves_the_job_time_to_say_so(
    job: Runs,
    then_publish: Callable[..., Job],
    portal: Portal,
    github: GitHub,
    environ: pytest.MonkeyPatch,
    clock: Clock,
) -> None:
    portal.says("release")
    for name in ("energy_library", "bacnet-ip", "line-speed", "field-tools"):
        kind = {"bacnet-ip": "kpl", "line-speed": "onnx", "field-tools": "kps"}
        github.attach(f"{name}-2.2.0.{kind.get(name, 'kcl')}", b"file")
    found = job("find")
    portal.says("upload-started", "failure-recorded")
    opens = door._OPENER.open

    def hangs(request: Any, timeout: float) -> Any:
        if request.get_method() == "PUT":
            clock.now += timeout
            raise TimeoutError
        return opens(request, timeout=timeout)

    environ.setattr(door._OPENER, "open", hangs)
    environ.setenv("MARKETPLACE_BUDGET_SECONDS", "3000")
    started = clock.now
    done = then_publish(found)
    assert 3000 <= clock.now - started < 3060
    codes = [result["code"] for result in done.outputs["results"]]
    assert codes == ["NOT_STORED"] * 4 + ["NO_RELEASE_FILE"]
    assert len(portal.sent(FAILURES)) == 5


def test_one_listing_s_failure_leaves_the_others_and_fails_the_run(
    job: Runs, then_publish: Callable[..., Job], portal: Portal, github: GitHub
) -> None:
    portal.says("release")
    github.attach("bacnet-ip-2.2.0.kpl", b"package")
    found = job("find")
    portal.says("upload-started", "failure-recorded")
    portal.says("upload-reading", call=FINISH)
    # Two are read side by side, and the portal refuses one of them.
    portal.says("upload-refused", "upload-published")
    done = then_publish(found, LIBRARY, builds="failure")

    outcomes = {
        title: (result["outcome"], result["code"])
        for title, result in done.results.items()
    }
    assert done.code == 1
    assert outcomes == {
        "Energy library": ("FAILED", "NOT_AN_ARCHIVE"),
        "BACnet/IP": ("PUBLISHED", ""),
        "Line speed": ("FAILED", "NO_RELEASE_FILE"),
        "Field tools": ("FAILED", "BUILD_FAILED"),
        "Pump model": ("FAILED", "NO_RELEASE_FILE"),
    }
    # The portal knows what it refused itself, and is told of the rest.
    told = [asked.sent["code"] for asked in portal.sent(FAILURES)]
    assert told == ["NO_RELEASE_FILE", "BUILD_FAILED", "NO_RELEASE_FILE"]
    assert "Build Field tools shows why" in done.results["Field tools"]["message"]


def test_a_refusal_that_stops_the_run_is_not_asked_for_again(
    job: Runs, then_publish: Callable[..., Job], portal: Portal, github: GitHub
) -> None:
    portal.says("release")
    github.attach("bacnet-ip-2.2.0.kpl", b"package")
    found = job("find")
    spent = {"code": "SCANS_SPENT", "detail": "No scans are left.", "retry_after": None}
    portal.gives(START, Answer(400, spent))
    done = then_publish(found, LIBRARY)
    assert {result["code"] for result in done.results.values()} == {"SCANS_SPENT"}
    assert (len(portal.sent(START)), portal.sent(FAILURES)) == (1, [])


@pytest.mark.parametrize("said", ["Draft 1.5.0 is ready to publish.", ""])
def test_a_draft_says_why_it_is_one(
    job: Runs,
    then_publish: Callable[..., Job],
    portal: Portal,
    github: GitHub,
    said: str,
) -> None:
    github.branches["main"] = None
    one(portal)
    found = job("find")
    portal.says("upload-started")
    portal.says("upload-drafted")["message"] = said
    portal.says("upload-reading", call=FINISH)
    done = then_publish(found, LIBRARY)
    assert portal.sent(START)[0].sent["on_branch"] is False
    (result,) = done.outputs["results"]
    assert (done.code, result["outcome"]) == (0, "DRAFTED")
    assert result["message"] == (said or "1.5.0 is a draft for an admin to publish.")


@pytest.mark.parametrize(
    ("later", "outcome", "code"),
    [
        ("release-skipped", "SKIPPED", ""),
        ("release-refused", "FAILED", "LINKED_BY_GONE"),
    ],
)
def test_the_later_sign_in_decides(
    job: Runs,
    then_publish: Callable[..., Job],
    portal: Portal,
    later: str,
    outcome: str,
    code: str,
) -> None:
    one(portal)
    found = job("find")
    portal.answers[SIGN_IN].clear()
    portal.says(later, "failure-recorded")
    done = then_publish(found, LIBRARY)
    result = done.results["Energy library"]
    assert (result["outcome"], result["code"]) == (outcome, code)
    assert done.code == bool(code)
    assert (portal.sent(START), len(portal.sent(FAILURES))) == ([], int(bool(code)))


def test_a_run_with_nothing_to_publish_ends_with_find(
    job: Runs, portal: Portal
) -> None:
    portal.says("release-skipped")
    found = job("find")
    assert (found.code, found.outputs["builds"], found.outputs["publish"]) == (
        0,
        [],
        False,
    )
    assert found.results["Energy library"]["message"] in found.log
    assert found.results["Energy library"]["outcome"] == "SKIPPED"
    assert "Skipped" in found.summary


def test_a_read_that_outlasts_the_job_fails_and_tells_where_it_ends(
    job: Runs,
    then_publish: Callable[..., Job],
    portal: Portal,
    environ: pytest.MonkeyPatch,
) -> None:
    one(portal)
    found = job("find")
    environ.setenv("MARKETPLACE_BUDGET_SECONDS", "30")
    portal.says("upload-started", "upload-reading")
    portal.says("upload-reading", call=FINISH)
    done = then_publish(found, LIBRARY)
    assert (done.code, done.results["Energy library"]["code"]) == (1, "STILL_READING")
    assert portal.sent(FAILURES) == []


@pytest.fixture
def pull_request(environ: pytest.MonkeyPatch) -> None:
    environ.setenv("GITHUB_EVENT_NAME", "pull_request")


@pytest.mark.usefixtures("pull_request")
@pytest.mark.parametrize(
    ("change", "code", "outcome", "said"),
    [
        ({}, 0, "CHECKED", "ready to publish"),
        ({"versions": ["2.2.0"]}, 0, "CHECKED", "Raise the version"),
        ({"package_name": "other"}, 1, "FAILED", "is the package energy_library"),
        ({"max_bytes": 10}, 1, "FAILED", "too large"),
    ],
)
def test_a_pull_request_s_file_is_checked_and_not_sent(
    job: Runs,
    then_publish: Callable[..., Job],
    portal: Portal,
    change: dict[str, Any],
    code: int,
    outcome: str,
    said: str,
) -> None:
    portal.says("pull-request")["links"][0]["listing"] |= change
    done = then_publish(job("find"), LIBRARY)
    (result,) = done.outputs["results"]
    assert (done.code, result["outcome"]) == (code, outcome)
    assert said in result["message"]
    assert {portal.call(asked) for asked in portal.asked} == {SIGN_IN}


@pytest.mark.usefixtures("pull_request")
def test_a_pull_request_to_a_branch_no_listing_is_linked_to_ends_with_find(
    job: Runs, portal: Portal
) -> None:
    why = portal.says("pull-request-skipped")["skipped"]
    found = job("find")
    assert (found.code, found.outputs["publish"], found.results) == (0, False, {})
    assert f"::notice::{why}" in found.log
    assert "No listing is linked to next" in found.summary


@pytest.mark.usefixtures("pull_request")
def test_a_pull_request_passes_while_the_portal_is_down(
    job: Runs, then_publish: Callable[..., Job], portal: Portal, clock: Clock
) -> None:
    portal.says("pull-request")
    found = job("find")
    portal.answers[SIGN_IN] = [Answer(502, b"<html>")]
    for done in (job("find"), then_publish(found, LIBRARY)):
        assert done.code == 0
        assert "::warning::The pull request was not checked." in done.log
        assert "was not checked" in done.summary
    # It does not hold the pull request up for as long as a release waits.
    assert clock.now < 300


@pytest.mark.usefixtures("pull_request")
def test_a_fork_s_pull_request_passes_with_a_notice(
    job: Runs, environ: pytest.MonkeyPatch
) -> None:
    environ.delenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    found = job("find")
    assert (found.code, found.outputs["publish"], found.results) == (0, False, {})
    assert "::notice::GitHub gives a pull request from a fork no token" in found.log


def test_a_release_fails_while_the_portal_is_down(
    job: Runs, then_publish: Callable[..., Job], portal: Portal
) -> None:
    one(portal)
    found = job("find")
    portal.answers[SIGN_IN] = [Answer(502, b"<html>")]
    done = then_publish(found, LIBRARY)
    result = done.results["Energy library"]
    assert (done.code, result["code"]) == (1, "PORTAL_UNREACHABLE")
    assert job("find").code == 1


def test_a_run_that_cannot_sign_in_says_why_on_its_summary(
    job: Runs, portal: Portal, environ: pytest.MonkeyPatch
) -> None:
    portal.says("not-linked")
    found = job("find")
    assert (found.code, found.outputs) == (1, {})
    assert "No listing of northfield is published by" in found.summary
    assert "NOT\\_LINKED" in found.summary
    environ.setenv("MARKETPLACE_PORTAL", "Dev")
    found = job("find")
    assert found.log == (
        "::error::The portal input is Dev. It takes production or dev.\n"
    )
    assert "It takes production or dev" in found.summary


def test_secrets_are_masked_before_anything_is_said(
    job: Runs, then_publish: Callable[..., Job], portal: Portal
) -> None:
    one(portal)
    found = job("find")
    portal.says("upload-started", "upload-published")
    portal.says("upload-reading", call=FINISH)
    done = then_publish(found, LIBRARY)
    lines = done.log.splitlines()
    masks = [line for line in lines if line.startswith("::add-mask::")]
    assert lines[: len(masks) - 1] == masks[:-1]
    assert [mask.removeprefix("::add-mask::")[:9] for mask in masks] == [
        "request-t",
        "run-token",
        "grant-1",
        portal.url[:9],
    ]


def test_hostile_text_reaches_the_publisher_as_text(
    job: Runs, then_publish: Callable[..., Job], portal: Portal, github: GitHub
) -> None:
    def hostile(name: str) -> None:
        listing = portal.says(name)["links"][0]["listing"]
        listing |= {"title": HOSTILE, "url": f"{portal.url}/>)<b>{HOSTILE}"}

    hostile("release")
    github.attach(f"energy_library-2.2.0{HOSTILE}.kcl", b"library")
    del portal.answers[SIGN_IN][0].body["links"][1:]
    found = job("find")
    refused = {"code": f"NEW{HOSTILE}", "detail": HOSTILE, "retry_after": None}
    portal.gives(START, Answer(400, refused))
    done = then_publish(found)

    for finished in (found, done):
        starts = ("::add-mask::", "::error::", "::notice::", "::warning::", "- ")
        assert all(line.startswith(starts) for line in finished.log.splitlines())
        assert "\u202e" not in finished.log + finished.summary
    row = done.summary.splitlines()[4]
    assert row.count(" | ") == 3 + row.count("\\ | ")
    bare = row.replace("\\\\", "").replace("\\<", "").replace("\\[", "")
    assert not {"<", "["} & set(bare)
    (result,) = done.outputs["results"]
    assert "\n" not in result["title"] + result["message"] + result["url"]


def test_notes_and_license_fit_the_portal_s_request(
    job: Runs,
    then_publish: Callable[..., Job],
    portal: Portal,
    github: GitHub,
    tmp_path: Path,
) -> None:
    # As the publisher has corrected them since the event.
    github.release = {"id": 7, "body": "\x01é\n" * 90_000, "prerelease": True}
    (tmp_path / "source" / "LICENSE").write_bytes(b"\xff\x00" * 60_000)
    one(portal)
    found = job("find")
    portal.says("upload-skipped")
    done = then_publish(found, LIBRARY)
    (started,) = portal.sent(START)
    assert 0.9 * 256 * 1024 < len(started.body) <= 256 * 1024
    notes = started.sent["release_notes"]
    assert github.release["body"].startswith(notes) and notes
    assert started.sent["prerelease"] is True
    assert "::warning::Energy library: the release's notes are longer" in done.log
    assert (done.code, done.results["Energy library"]["outcome"]) == (0, "SKIPPED")


def test_a_plan_github_dropped_says_why(
    job: Runs, environ: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    environ.setenv("MARKETPLACE_PLAN", "")
    done = job("publish", "--built", str(tmp_path / "none"))
    assert done.code == 1
    assert "secrets: inherit" in done.log


def test_an_error_of_the_script_s_own_prints_nothing_it_was_given(
    job: Runs, environ: pytest.MonkeyPatch
) -> None:
    def broken(*args: object) -> None:
        raise ValueError("a\n::error::b")

    environ.setattr(marketplace, "Run", broken)
    done = job("find")
    assert done.code == 1
    assert done.log.splitlines()[-1] == (
        "::error::The workflow's own script failed (ValueError)."
    )
    assert "\n::error::b" not in done.log
