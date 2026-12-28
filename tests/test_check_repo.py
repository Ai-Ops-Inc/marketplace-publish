"""What publishers copy, call and read agrees with what runs."""

from __future__ import annotations

import shutil
from pathlib import Path

import check_repo
import pytest


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for part in (".github", "contract", "examples", "locks"):
        shutil.copytree(check_repo.ROOT / part, tmp_path / part)
    shutil.copy(check_repo.ROOT / "README.md", tmp_path)
    return tmp_path


@pytest.mark.parametrize(
    ("path", "old", "new", "problem"),
    [
        # The job that runs a publisher's code gets no more than the repository to read.
        (
            "workflows/publish.yml",
            "    permissions:\n      contents: read\n    strategy:",
            "    permissions:\n      contents: read\n      id-token: write\n    strategy:",
            "The jobs of publish.yml may",
        ),
        ("workflows/publish.yml", "\npermissions: {}", "", "needs permissions: {}"),
        ("workflows/publish.yml", "ubuntu-24.04", "ubuntu-latest", "ubuntu-latest"),
        ("workflows/ci.yml", "    timeout-minutes: 5\n", "", "timeout-minutes"),
        (
            "workflows/publish.yml",
            "${{ github.token }}",
            "${{ secrets.GITHUB_TOKEN }}",
            "may not use secrets.GITHUB_TOKEN",
        ),
        (
            "workflows/ci.yml",
            "${{ github.token }}",
            "${{ toJSON(secrets) }}",
            "secrets",
        ),
        ("workflows/move-v1.yml", "    environment: v1\n", "", "anyone's approval"),
        ("workflows/ci.yml", "pull_request:", "workflow_call:", "ci.yml can be called"),
        ("workflows/ci.yml", "[checks, locks, fixtures]", "[checks]", "ci-ok"),
    ],
)
def test_a_workflow_that_may_do_more_is_found(
    root: Path, path: str, old: str, new: str, problem: str
) -> None:
    changed(root / ".github" / path, old, new)
    assert any(problem in found for found in check_repo.problems(root))


@pytest.mark.parametrize(
    ("path", "old", "new", "problem"),
    [
        ("marketplace.yml", "@v1", "@main", "does not call"),
        ("marketplace.yml", "id-token: write", "id-token: read", "grants"),
        ("marketplace.yml", "organization:", "company:", "not what publish.yml"),
        ("marketplace-dev.yml", "portal: dev", "portal: test", "names a portal"),
        ("marketplace-tag.yml", "'*/v*', ", "", "is not the text made from"),
    ],
)
def test_an_example_that_would_not_run_is_found(
    root: Path, path: str, old: str, new: str, problem: str
) -> None:
    changed(root / "examples" / path, old, new)
    assert any(problem in found for found in check_repo.problems(root))


def test_the_readme_follows_its_sources(root: Path) -> None:
    changed(root / "contract" / "codes.json", "The tag is not v and a version.", "New.")
    assert check_repo.problems(root) == [
        "README.md is out of date. Run .venv/bin/python scripts/check_repo.py --write."
    ]
    check_repo.write(root)
    assert check_repo.problems(root) == []
    assert "| `BAD_TAG` | New. |" in (root / "README.md").read_text(encoding="utf-8")


def test_a_code_without_advice_and_a_block_that_went_missing_are_found(
    root: Path,
) -> None:
    changed(root / "README.md", "<!-- end codes -->", "")
    assert "does not hold each of" in check_repo.problems(root)[0]
    changed(root / "contract" / "codes.json", '"BAD_TAG"', '"NEW_CODE"')
    assert "differ in BAD_TAG, NEW_CODE" in check_repo.problems(root)[0]


def changed(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")
