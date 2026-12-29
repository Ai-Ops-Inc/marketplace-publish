"""The files of ``contract/`` agree with each other, with the scripts and with ``publish.yml``."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

import door
import files
import github
import marketplace
import plan
import pytest
import yaml
from shapes import misfits
from stubs import CONTRACT

ROOT = CONTRACT.parent
DOOR = json.loads((CONTRACT / "door.schema.json").read_text(encoding="utf-8"))
RECORDED = sorted((CONTRACT / "fixtures" / "door").glob("*.json"))
SCRIPTS = [Path(module.__file__) for module in (door, files, github, marketplace, plan)]
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/publish.yml").read_text("utf-8"))


@pytest.mark.parametrize("path", RECORDED, ids=lambda path: path.stem)
def test_a_recorded_answer_has_the_door_s_shape(path: Path) -> None:
    found = json.loads(path.read_text(encoding="utf-8"))
    answers = DOOR["endpoints"][found["request"]]["answers"]
    name = answers.get(str(found["status"]), "Refusal")
    assert (name == "Refusal") == (found["status"] >= 400)
    assert misfits(found["answer"], DOOR["answers"][name], DOOR) == []


def test_the_codes_and_the_door_say_the_same() -> None:
    rules = ("retry", "stops_run", "reported")
    assert {
        code: {rule: row[rule] for rule in rules} for code, row in door.CODES.items()
    }.items() <= DOOR["codes"].items()
    assert (DOOR["base"], DOOR["grant_header"]) == (door.BASE, door.GRANT_HEADER)


def raised(path: Path) -> Iterator[str]:
    """The codes a script writes out where it refuses something."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else ""
        name = name or (node.func.attr if isinstance(node.func, ast.Attribute) else "")
        # opened's second argument is the code of no answer. A wrong input has none.
        at = {"Refused": 0, "NoAnswer": 0, "opened": 1}.get(name)
        given = None if at is None else node.args[at]
        if isinstance(given, ast.Constant) and given.value:
            yield given.value


def test_the_scripts_raise_only_codes_of_the_contract() -> None:
    found = {code for path in SCRIPTS for code in raised(path)}
    assert len(found) > 10
    assert found | door.OUTAGES <= door.CODES.keys()


def job_step(job: str) -> dict[str, Any]:
    return next(
        step
        for step in WORKFLOW["jobs"][job]["steps"]
        if "marketplace.py" in step.get("run", "")
    )


def test_the_workflow_gives_each_job_what_its_script_reads() -> None:
    read = {
        name
        for path in SCRIPTS
        for name in re.findall(
            r"env\(.(MARKETPLACE_\w+|GITHUB_TOKEN).\)", path.read_text()
        )
    }
    publishes = {
        "MARKETPLACE_PLAN",
        "MARKETPLACE_BUILD_RESULT",
        "MARKETPLACE_BUILD_FILES",
    }
    assert job_step("find")["env"].keys() == read - publishes
    assert job_step("publish")["env"].keys() == read


def test_the_workflow_passes_on_what_the_scripts_write() -> None:
    source = Path(marketplace.__file__).read_text(encoding="utf-8")
    written = set(re.findall(r'runner\.output\(\s*"(\w+)"', source))
    assert WORKFLOW["jobs"]["find"]["outputs"].keys() == written
    used = set(re.findall(r"needs\.find\.outputs\.(\w+)", yaml.safe_dump(WORKFLOW)))
    assert used <= written


def test_publish_runs_when_a_build_failed_and_the_results_are_always_a_list() -> None:
    build, publish = WORKFLOW["jobs"]["build"], WORKFLOW["jobs"]["publish"]
    assert build["strategy"]["fail-fast"] is False
    assert publish["if"].removeprefix("${{ ").removesuffix(" }}").split(" && ") == [
        "!cancelled()",
        "needs.find.result == 'success'",
        "needs.find.outputs.publish == 'true'",
    ]
    # YAML 1.1 reads the key on as true.
    results = WORKFLOW[True]["workflow_call"]["outputs"]["results"]["value"]
    assert results.removeprefix("${{ ").removesuffix(" }}").split(" || ") == [
        "jobs.publish.outputs.results",
        "jobs.find.outputs.results",
        "'[]'",
    ]


@pytest.mark.parametrize("job", ["find", "publish"])
def test_a_job_s_waits_leave_it_time_to_say_what_happened(job: str) -> None:
    seconds = int(job_step(job)["env"]["MARKETPLACE_BUDGET_SECONDS"])
    assert seconds <= WORKFLOW["jobs"][job]["timeout-minutes"] * 60 - 180


def test_the_readme_gives_the_workflow_s_times() -> None:
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    seconds = int(job_step("publish")["env"]["MARKETPLACE_BUDGET_SECONDS"])
    assert f"reads the file, for up to {seconds // 60} minutes." in readme
    (days,) = (
        step["with"]["retention-days"]
        for step in WORKFLOW["jobs"]["build"]["steps"]
        if "retention-days" in step.get("with", {})
    )
    assert f"which GitHub deletes after {days} days." in readme


def test_each_build_gives_the_hash_of_its_own_file_alone() -> None:
    build = WORKFLOW["jobs"]["build"]
    assert build["outputs"] == {
        f"file_{n}": f"${{{{ matrix.number == {n} && steps.check.outputs.file || '' }}}}"
        for n in range(1, plan.MAX_BUILDS + 1)
    }
    (check,) = (step for step in build["steps"] if step.get("id") == "check")
    assert 'echo "file=' in check["run"]


def test_the_jobs_agree_on_a_build(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded = json.loads((CONTRACT / "fixtures/door/release.json").read_text("utf-8"))
    link = recorded["answer"]["links"][0]
    build = link["plan"]["build"]
    lines = json.loads(plan.LINES.read_text(encoding="utf-8"))["lines"]
    locked = lines[build["line"]]["builders"].items()
    build["builder"], build["lock_sha256"] = next(iter(locked))
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "3")
    given = plan.build_entry(link, 1, ROOT)

    read = set(re.findall(r"matrix\.(\w+)", yaml.safe_dump(WORKFLOW["jobs"]["build"])))
    assert read <= given.keys()
    lock = f"locks/koios-{given['line']}/{given['builder']}/builder.txt"
    assert (ROOT / lock).is_file()

    (pattern,) = (
        step["with"]["pattern"]
        for step in WORKFLOW["jobs"]["publish"]["steps"]
        if "pattern" in step.get("with", {})
    )
    pattern = pattern.replace("${{ needs.find.outputs.attempt }}", "3")
    pattern = pattern.replace("${{ fromJSON(needs.find.outputs.call) }}", plan.call())
    assert fnmatch(files.ARTIFACT_PREFIX + given["id"], pattern)
    # Another call of the same run, and an earlier attempt of this one.
    monkeypatch.setenv("MARKETPLACE_ORGANIZATION", "someone-else")
    others = [plan.build_entry(link, 1, ROOT)["id"]]
    monkeypatch.delenv("MARKETPLACE_ORGANIZATION")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    others.append(plan.build_entry(link, 1, ROOT)["id"])
    assert not [id for id in others if fnmatch(files.ARTIFACT_PREFIX + id, pattern)]
