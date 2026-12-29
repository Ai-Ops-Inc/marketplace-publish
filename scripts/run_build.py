"""Run the Build job of publish.yml on this machine, for CI and maintainers.

The steps are read from publish.yml, so a fixture is built with the commands a
publisher's run uses and not with a copy of them. A step that uses an action is
stood in for by what the action leaves: the two checkouts, the Python, and the
folder the artifact is made from. An action or a condition this does not know
stops it, so a step added to the job cannot be passed over.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "publish.yml"
STOOD_IN_FOR = ("actions/checkout", "actions/setup-python")
UPLOAD = "actions/upload-artifact"


class BuildFailed(Exception):
    """The step that failed."""


def filled(text: object, context: dict[str, str]) -> str:
    """``${{ name }}`` replaced by its value, as GitHub does before a step runs."""
    return re.sub(
        r"\$\{\{\s*([\w.]+)\s*\}\}", lambda found: context[found[1]], str(text)
    )


def holds(condition: str, context: dict[str, str]) -> bool:
    found = re.fullmatch(r"([\w.]+) == '([^']*)'", condition)
    if found is None:
        raise BuildFailed(f"run_build.py cannot read the condition {condition}.")
    # GitHub compares strings without regard to case.
    return context[found[1]].casefold() == found[2].casefold()


def python_folder(version: str) -> Path:
    """The folder of an installed Python of the version, as setup-python puts on the path."""
    found = subprocess.run(
        [sys.executable, "-m", "uv", "python", "find", "--system", version],
        capture_output=True,
        text=True,
        check=True,
    )
    return Path(found.stdout.strip())


def run_build(checkout: Path, entry: dict[str, Any], work: Path) -> Path:
    """The folder the job's artifact is made from, after it built ``entry`` from ``checkout``.

    ``checkout`` is copied under its own name, which is the repository's.
    """
    workspace, temp = work / "workspace", work / "temp"
    for folder in (workspace, temp, work / "python"):
        folder.mkdir(parents=True)
    (workspace / ".marketplace-publish").symlink_to(ROOT)
    shutil.copytree(checkout, workspace / "src" / checkout.name, symlinks=True)
    (work / "python" / "python").symlink_to(python_folder(entry["python"]))
    context = {f"matrix.{key}": str(value) for key, value in entry.items()} | {
        "github.event.repository.name": checkout.name,
        "runner.temp": str(temp),
        "runner.environment": "github-hosted",
        "job.workflow_sha": "0" * 40,
        "job.workflow_repository": "Ai-Ops-Inc/marketplace-publish",
    }
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["build"]
    path_file, summary = temp / "path", work / "summary.md"
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "VIRTUAL"))
    }
    env |= {
        "CI": "true",
        "GITHUB_ACTIONS": "true",
        "GITHUB_PATH": str(path_file),
        "GITHUB_OUTPUT": str(work / "outputs"),
        "GITHUB_STEP_SUMMARY": str(summary),
        "GITHUB_WORKSPACE": str(workspace),
        "RUNNER_TEMP": str(temp),
    } | {name: filled(value, context) for name, value in job["env"].items()}
    artifact = None
    for step in job["steps"]:
        if "if" in step and not holds(step["if"], context):
            continue
        action = step.get("uses", "").partition("@")[0]
        if action == UPLOAD:
            artifact = Path(filled(step["with"]["path"], context))
        if action in (UPLOAD, *STOOD_IN_FOR):
            continue
        if action:
            raise BuildFailed(f"run_build.py does not know {action}.")
        added = path_file.read_text().split() if path_file.exists() else []
        path = [*reversed(added), str(work / "python"), env["PATH"]]
        own = {
            name: filled(value, context) for name, value in step.get("env", {}).items()
        }
        print(f"::group::{step['name']}", flush=True)
        done = subprocess.run(
            [
                "bash",
                "--noprofile",
                "--norc",
                "-eo",
                "pipefail",
                "-c",
                filled(step["run"], context),
            ],
            cwd=workspace,
            env=env | own | {"PATH": os.pathsep.join(path)},
            check=False,
        )
        print("::endgroup::", flush=True)
        if done.returncode:
            raise BuildFailed(f"The step {step['name']} failed.")
    if artifact is None:
        raise BuildFailed("The Build job hands no file on.")
    return artifact
