"""What a lock promises: only files Ai-OPs and PyPI stand behind, unchanged since."""

from __future__ import annotations

import base64
import io
import json
import shutil
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import lock
import pytest
import run_build
from build_inputs import Locked

LOCKED = "koios-1.x/1.3.3"
FILE = "koios_component_builder-1.3.3-py3-none-any.whl"
SHA256 = "a" * 64


@pytest.fixture
def locks(tmp_path: Path) -> Path:
    return Path(shutil.copytree(lock.LOCKS, tmp_path / "locks"))


def test_the_repositorys_locks_hold() -> None:
    assert lock.problems() == []


@pytest.mark.parametrize("name", ["builder.txt", "platform.txt", "imports.json"])
def test_a_change_to_any_file_of_a_lock_is_found(locks: Path, name: str) -> None:
    path = locks / LOCKED / name
    path.write_bytes(path.read_bytes() + b"\n")
    assert [p for p in lock.problems(locks) if f"{name} is not the file" in p]


def test_a_folder_the_table_does_not_name_is_found(locks: Path) -> None:
    shutil.copytree(locks / LOCKED, locks / "koios-1.x" / "1.3.4")
    assert lock.problems(locks) == ["locks/koios-1.x/1.3.4 is not in lines.json."]


def test_a_line_that_builds_libraries_takes_no_builder_before_the_floor(
    locks: Path,
) -> None:
    table = lock.read_table(locks)
    table["lines"]["1.x"]["builders"]["1.3.2"] = SHA256
    (locks / "lines.json").write_text(json.dumps(table))
    assert [p for p in lock.problems(locks) if "1.3.2 is older than 1.3.3" in p]


def provenance(sha256: str = SHA256, **publisher: str) -> dict[str, Any]:
    """PyPI's answer for a file, in the parts of it that are read."""
    statement = {"subject": [{"name": FILE, "digest": {"sha256": sha256}}]}
    encoded = base64.b64encode(json.dumps(statement).encode()).decode()
    return {
        "version": 1,
        "attestation_bundles": [
            {
                "publisher": {
                    "kind": "GitHub",
                    "claims": None,
                    "repository": "Ai-Ops-Inc/koios",
                    "workflow": "release-pypi.yml",
                    "environment": "release",
                }
                | publisher,
                "attestations": [{"version": 1, "envelope": {"statement": encoded}}],
            }
        ],
    }


def attested(monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any] | None) -> None:
    """Checks the builder's wheel against what PyPI answers, None being that it has nothing."""
    listed = {"urls": [{"filename": FILE, "digests": {"sha256": SHA256}}]}

    def fetch(url: str, body: Any = None) -> bytes:
        if not url.endswith("/provenance"):
            return json.dumps(listed).encode()
        if answer is None:
            raise lock.Failed(f"{url} answered 404.")
        return json.dumps(answer).encode()

    monkeypatch.setattr(lock, "fetch", fetch)
    lock.check_attestation(lock.BUILDER, "1.3.3", [SHA256])


def test_a_wheel_koioss_release_published_is_taken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attested(monkeypatch, provenance())


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {"version": 1, "attestation_bundles": []},
        provenance(kind="GitLab"),
        provenance(repository="someone/koios"),
        provenance(workflow="ci.yml"),
        provenance(environment="dev"),
        provenance(sha256="b" * 64),
    ],
    ids=["none", "empty", "kind", "repository", "workflow", "environment", "file"],
)
def test_a_wheel_anyone_else_published_is_not(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any] | None
) -> None:
    with pytest.raises(lock.Failed, match=FILE):
        attested(monkeypatch, answer)


PACKAGES = [Locked("numpy", "2.4.3", ()), Locked("scipy", "1.16.3", ())]


def advisories(monkeypatch: pytest.MonkeyPatch, results: list[Any]) -> None:
    """Checks PACKAGES against an answer in the form of OSV's querybatch."""
    answer = json.dumps({"results": results}).encode()
    monkeypatch.setattr(lock, "fetch", lambda url, body=None: answer)
    lock.check_advisories(PACKAGES)


def test_an_advisory_is_shown_and_a_malicious_package_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    known = {"vulns": [{"id": "GHSA-xxxx", "modified": "2026-01-01T00:00:00Z"}]}
    advisories(monkeypatch, [{}, known])
    assert "::warning::scipy 1.16.3 has GHSA-xxxx" in capsys.readouterr().out
    malicious = {"vulns": [{"id": "MAL-2026-1", "modified": "2026-01-01T00:00:00Z"}]}
    with pytest.raises(lock.Failed, match=r"malicious: numpy 2\.4\.3 \(MAL-2026-1\)"):
        advisories(monkeypatch, [malicious, known])


@pytest.mark.parametrize("results", [[], [{}], [{}, {"next_page_token": "x"}]])
def test_an_answer_that_leaves_packages_out_fails(
    monkeypatch: pytest.MonkeyPatch, results: list[Any]
) -> None:
    with pytest.raises(lock.Failed, match="OSV"):
        advisories(monkeypatch, results)


def test_osv_out_of_reach_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: Any, timeout: float) -> None:
        raise urllib.error.HTTPError(
            request.full_url, 403, "no", Message(), io.BytesIO()
        )

    monkeypatch.setattr(lock.urllib.request, "urlopen", refuse)
    with pytest.raises(lock.Failed, match=r"api\.osv\.dev.* answered 403"):
        lock.check_advisories(PACKAGES)


def test_the_imports_of_a_wheel_are_its_top_level_modules() -> None:
    record = (
        "dateutil/tz/tz.py,sha256=x,1\nsix.py,sha256=x,1\n_cffi.cpython-312.so,,\n"
        "ns/a/b.so,,\ndocs/index.txt,,\njson/__init__.py,,\n../../bin/x.py,,\n"
        "x-1.0.dist-info/METADATA,,\nx-1.0.data/scripts/run.py,,\n"
    )
    assert lock.imported_as(record) == {"dateutil", "six", "_cffi", "ns"}


def test_a_step_of_the_job_that_is_not_known_stops_the_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workflow = tmp_path / "publish.yml"
    monkeypatch.setattr(run_build, "WORKFLOW", workflow)
    entry = {"id": "acme", "kind": "kcl", "python": "3.12"}
    steps = {
        "does not know": {"uses": "someone/else@v1"},
        "cannot read": {"if": "failure()", "run": "true", "name": "x"},
        "x failed": {"if": "matrix.kind == 'kcl'", "run": "false", "name": "x"},
        "hands no file on": {"if": "matrix.kind == 'kps'", "run": "false", "name": "x"},
    }
    for number, (why, step) in enumerate(steps.items()):
        job = {"jobs": {"build": {"env": {}, "steps": [step]}}}
        workflow.write_text(json.dumps(job))
        with pytest.raises(run_build.BuildFailed, match=why):
            run_build.run_build(
                lock.FIXTURES / "acme-blend", entry, tmp_path / str(number)
            )
