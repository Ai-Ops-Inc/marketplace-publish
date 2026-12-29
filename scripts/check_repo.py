"""Check what publishers rely on in this repository, and render the README's tables from their sources.

    check_repo.py            fail on a problem, or on a README that is out of date
    check_repo.py --write    render the README and the example callers again

publish.yml is the one workflow anyone may call. What a caller has to give it,
what each of its jobs may do and the text of the examples are compared with each
other here, and check_release.py compares publish.yml with the last release.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ".github/workflows"
PUBLISH = f"{WORKFLOWS}/publish.yml"
REPOSITORY = "https://github.com/Ai-Ops-Inc/marketplace-publish"
CALL = f"Ai-Ops-Inc/marketplace-publish/{PUBLISH}@v1"
RUNNER = "ubuntu-24.04"
READS, SIGNS_IN = {"contents": "read"}, {"contents": "read", "id-token": "write"}
# What each job of publish.yml may do. The build job runs a publisher's code.
MAY = {"find": SIGNS_IN, "build": READS, "publish": SIGNS_IN}
# The workflows that may use a secret, and the only one there is.
SECRET = "TAG_DEPLOY_KEY"
HOLDS_THE_KEY = {"release.yml", "move-v1.yml"}

ON_RELEASE = "  release:\n    types: [published]\n"
ON_TAG = "  push: { tags: ['v*', '*/v*', '*-v*'] }\n"
# Each other example, from the first.
EXAMPLE = "marketplace.yml"
VARIANTS: dict[str, Callable[[str], str]] = {
    "marketplace-tag.yml": lambda caller: caller.replace(ON_RELEASE, ON_TAG),
    "marketplace-dev.yml": lambda caller: f"{caller}      portal: dev\n",
}

_BLOCK = re.compile(r"(<!-- begin (\S+) -->\n).*?(<!-- end \2 -->)", re.S)


def load(root: Path, path: str) -> Any:
    text = (root / path).read_text(encoding="utf-8")
    return json.loads(text) if path.endswith(".json") else yaml.safe_load(text)


def on(workflow: dict[Any, Any]) -> Any:
    """A workflow's triggers. YAML 1.1 reads the key ``on`` as true."""
    return workflow.get("on", workflow.get(True))


def called(workflow: dict[Any, Any]) -> dict[str, Any]:
    return on(workflow)["workflow_call"]


# ── The checks ─────────────────────────────────────────────────────────


def workflow_problems(root: Path) -> Iterator[str]:
    for path in sorted((root / WORKFLOWS).iterdir()):
        name, text = path.name, path.read_text(encoding="utf-8")
        workflow = yaml.safe_load(text)
        if "workflow_call" in str(on(workflow)) and name != "publish.yml":
            yield f"{name} can be called. publish.yml is the only workflow for callers."
        if workflow.get("permissions") != {}:
            yield f"{name} needs permissions: {{}} at its top, so each job says its own."
        for job_id, job in workflow["jobs"].items():
            if job.get("runs-on") != RUNNER:
                yield f"{name}: {job_id} runs on {job.get('runs-on')}, not {RUNNER}."
            if "permissions" not in job or "timeout-minutes" not in job:
                yield f"{name}: {job_id} needs its own permissions and timeout-minutes."
            if "secrets" in job:
                yield f"{name}: {job_id} passes secrets on."
            if SECRET in str(job) and not job.get("environment"):
                yield f"{name}: {job_id} takes {SECRET} without anyone's approval."
        for expression in re.findall(r"\$\{\{(.*?)\}\}", text, re.S):
            if "secrets" in expression.lower() and not (
                name in HOLDS_THE_KEY and expression.strip() == f"secrets.{SECRET}"
            ):
                yield f"{name} may not use {expression.strip()}."


def ci_problems(root: Path) -> Iterator[str]:
    jobs = load(root, f"{WORKFLOWS}/ci.yml")["jobs"]
    if {*jobs["ci-ok"]["needs"], "ci-ok"} != jobs.keys():
        yield "ci-ok does not wait for every other job of ci.yml."


def publish_problems(root: Path) -> Iterator[str]:
    publish = load(root, PUBLISH)
    given = {name: job.get("permissions") for name, job in publish["jobs"].items()}
    if given != MAY:
        yield f"The jobs of publish.yml may {given}, not {MAY}."
    if set(on(publish)) != {"workflow_call"}:
        yield "publish.yml starts on something other than a call."


def example_problems(root: Path) -> Iterator[str]:
    publish = load(root, PUBLISH)
    inputs = called(publish)["inputs"]
    portals = load(root, "contract/portals.json")
    if inputs["portal"]["default"] not in portals:
        yield "publish.yml's default portal is not in contract/portals.json."
    required = {name for name, given in inputs.items() if given.get("required")}
    examples = {path.name: path for path in (root / "examples").iterdir()}
    if examples.keys() != {EXAMPLE, *VARIANTS}:
        yield f"examples/ holds {', '.join(sorted(examples))}."
        return
    for name, path in examples.items():
        ((_, job),) = load(root, f"examples/{name}")["jobs"].items()
        passed = job["with"]
        if job["uses"] != CALL or "secrets" in job:
            yield f"examples/{name} does not call {CALL} alone."
        if job["permissions"] != SIGNS_IN:
            yield f"examples/{name} grants {job['permissions']}, not {SIGNS_IN}."
        if not required <= passed.keys() <= inputs.keys():
            yield f"examples/{name} gives {', '.join(passed)}, not what publish.yml takes."
        if passed.get("portal", "production") not in portals:
            yield f"examples/{name} names a portal that contract/portals.json does not."
        if name in VARIANTS and path.read_text("utf-8") != example(root, name):
            yield f"examples/{name} is not the text made from {EXAMPLE}."


def example(root: Path, name: str) -> str:
    caller = (root / "examples" / EXAMPLE).read_text(encoding="utf-8")
    return VARIANTS[name](caller)


# ── The README's blocks ────────────────────────────────────────────────

# What a publisher does about each code of contract/codes.json. The README says above
# the table what each way of running again reads again.
ASK_AI_OPS = (
    "Run all jobs again. If it happens again, tell Ai-OPs on the portal's Support page."
)
SIGN_IN_AGAIN = "The workflow signs in again by itself. If the run still fails with it, run the failed jobs again."
OUTAGE = "Run the failed jobs again. A pull request passes with a warning."
REPLACE_FILE = "Replace a file you attached to the release and run all jobs again. For a file that comes from the repository, publish a release with a new tag."
TO_DO = {
    "UNAVAILABLE": "Wait until the marketplace opens on the portal, and run all jobs again. A pull request passes with a warning.",
    "NO_ID_TOKEN": "Give the job that calls the workflow `id-token: write`, as in the file above, and publish a release with a new tag.",
    "PORTAL_UNREACHABLE": OUTAGE,
    "GITHUB_UNREACHABLE": OUTAGE,
    "BAD_TOKEN": ASK_AI_OPS,
    "NOT_LINKED": "On the listing's Settings › GitHub, link this repository and this workflow file, with the event that started the run, and run all jobs again. Check the `organization` input too.",
    "WORKFLOW_NOT_ACCEPTED": "Call `Ai-Ops-Inc/marketplace-publish` at `@v1` or at the commit of a current release, and not a copy or a fork. Then publish a release with a new tag.",
    "SELF_HOSTED_RUNNER": "Run on GitHub's runners. The workflow asks for `ubuntu-24.04`, so no runner of yours may carry that label. Then run all jobs again.",
    "BAD_REQUEST": ASK_AI_OPS,
    "TOO_LARGE": "Shorten the LICENSE file and publish a release with a new tag. The workflow cuts long release notes itself.",
    "NO_GRANT": SIGN_IN_AGAIN,
    "BAD_GRANT": SIGN_IN_AGAIN,
    "GRANT_EXPIRED": SIGN_IN_AGAIN,
    "NO_UPLOAD": "Run the failed jobs again.",
    "PULL_REQUEST": "Nothing. A pull request's file is checked and not published.",
    "NO_TAG": "Start the workflow with a release or a pushed version tag.",
    "BAD_TAG": "Publish a release with a tag of `v` and the version, such as `v1.2.0`.",
    "TAG_MISMATCH": f"Give the tag and the file the same version. {REPLACE_FILE}",
    "BAD_VERSION": "Publish a release with a version such as `1.2.0` or `1.3.0-rc.1`.",
    "VERSION_BEHIND": "Release a number above the highest that shares its major and minor, such as `1.2.6` after `1.2.5`.",
    "NOT_A_PRERELEASE": "Clear the release's pre-release box on GitHub and run the failed jobs again. Or publish a release with a pre-release version.",
    "MARKED_AS_RELEASE": "Tick the release's pre-release box on GitHub and run the failed jobs again. Or publish a release with a full version.",
    "LINKED_BY_GONE": "An admin of the listing replaces the link on its Settings › GitHub. Then run all jobs again.",
    "REFUSED": f"Read the sentence beside it and correct the file. {REPLACE_FILE}",
    "STORAGE_FULL": "Discard drafts, or remove versions you no longer need and delete them, then run the failed jobs again.",
    "SCANS_SPENT": "Run the failed jobs again later.",
    "QUEUE_FULL": "The workflow waits and tries again. If the run ends first, run the failed jobs again.",
    "LINE_NOT_BUILT": "Choose another Koios line on the listing's Settings, or attach the file to the release. Then run all jobs again.",
    "BUILDER_NOT_LOCKED": "Choose one of the builders above on the listing's Settings, and run all jobs again.",
    "PLAN_CHANGED": "Run all jobs again.",
    "NO_RELEASE_FILE": "Attach the file to the release and run the failed jobs again. A run that a tag started reads no release, so publish a release instead. Or keep the one model or symbol pack in the listing's folder, and publish a release with a new tag.",
    "SEVERAL_RELEASE_FILES": "Leave one file for the listing on the release, named as its package or address and the version. Then run the failed jobs again.",
    "RELEASE_FILE_UNREADABLE": "If it happens again, delete the file from the release on GitHub, attach it again and run all jobs again.",
    "NO_FOLDER": "Correct the folder on the listing's Settings and run all jobs again. Or commit the folder and publish a release with a new tag. A symbolic link is not followed.",
    "BUILD_FAILED": "Open the run on GitHub and read the listing's Build job. Its last lines say what to change. After a change in the repository, publish a release with a new tag.",
    "BUILD_OUTPUT": "Name no artifact of another job `marketplace-` and something. Then run all jobs again. That also builds the listings past the 50 of one run, once the others are published.",
    "NOT_STORED": "If it happens again, tell Ai-OPs on the portal's Support page.",
    "STILL_READING": "Look at the listing's Settings for the outcome. Nothing has to be run again.",
    "BAD_REPORT": ASK_AI_OPS,
}


def table(heads: list[str], rows: Iterator[list[str]]) -> str:
    lines = [heads, ["---"] * len(heads), *rows]
    return "".join(f"| {' | '.join(line)} |\n" for line in lines)


def _inputs(root: Path) -> str:
    inputs = called(load(root, PUBLISH))["inputs"]
    return table(
        ["Input", "Required", "Default", "What it is"],
        (
            [
                f"`{name}`",
                "yes" if given.get("required") else "no",
                f"`{given['default']}`" if "default" in given else "",
                given["description"],
            ]
            for name, given in inputs.items()
        ),
    )


def _outputs(root: Path) -> str:
    outputs = called(load(root, PUBLISH))["outputs"]
    result = load(root, "contract/results.schema.json")["items"]
    return "\n".join(
        [
            table(
                ["Output", "What it is"],
                ([f"`{n}`", given["description"]] for n, given in outputs.items()),
            ),
            "Each entry of `results` has these fields:\n",
            table(
                ["Field", "What it is"],
                (
                    [f"`{n}`", field["description"]]
                    for n, field in result["properties"].items()
                ),
            ),
        ]
    )


def _jobs(root: Path) -> str:
    jobs = load(root, PUBLISH)["jobs"]
    lines = ["```mermaid", "flowchart LR"]
    for name, job in jobs.items():
        title = re.sub(r"\$\{\{.*?\}\}", "each file", job["name"])
        lines.append(
            f'  {name}["<b>{title}</b><br>{"<br>".join(_grants(job))}'
            f'<br>up to {job["timeout-minutes"]} minutes"]'
        )
    for name, job in jobs.items():
        needs = job.get("needs", [])
        for before in [needs] if isinstance(needs, str) else needs:
            lines.append(f"  {before} --> {name}")
    return "\n".join([*lines, "```", ""])


def _grants(job: dict[str, Any]) -> list[str]:
    return [f"{what}: {how}" for what, how in job["permissions"].items()]


def _lines(root: Path) -> str:
    given = load(root, "locks/lines.json")
    return table(
        [
            "Koios line",
            "Python",
            "Builds",
            "Builder",
            "Exact builders",
            "Stacks are for",
        ],
        (
            [
                f"Koios {name}"
                + (" (what Always latest means)" if name == given["latest"] else ""),
                line["python"],
                ", ".join(f"`.{kind.lower()}`" for kind in line["kinds"]),
                f"koios-component-builder {line['builder']}",
                ", ".join(line["builders"]),
                ", ".join(f"`{tag}`" for tag in line["stack_platforms"]),
            ]
            for name, line in given["lines"].items()
        ),
    )


def _local(root: Path) -> str:
    """The Build job's commands, for the line and builder a new link gets."""
    given = load(root, "locks/lines.json")
    name = given["latest"]
    line = given["lines"][name]
    lock = f"--line {name} --builder {line['builder']}"
    reads = "python -I ../marketplace-publish/scripts/build_inputs.py read"
    platforms = " ".join(f"--platform {tag}" for tag in line["stack_platforms"])
    return f"""```bash
git clone --branch v1 {REPOSITORY} ../marketplace-publish
python{line["python"]} -m venv ../build-env && . ../build-env/bin/activate
python -m pip install --require-hashes \\
  -r ../marketplace-publish/locks/koios-{name}/{line["builder"]}/builder.txt

# The library in libraries/acme_tools
{reads} {lock} \\
  --kind kcl --source . --folder libraries/acme_tools --out ../build-inputs
python -m pip install --only-binary=:all: \\
  -c ../build-inputs/constraints.txt -r ../build-inputs/requirements.txt
koios-component-builder export libraries/acme_tools -o ../built --yes

# The stack in stacks/field_tools
{reads} {lock} \\
  --kind kps --source . --folder stacks/field_tools --out ../build-inputs
koios-component-builder export-stack -r ../build-inputs/requirements.txt \\
  --name field_tools -o ../built \\
  {platforms}
```
"""


def _codes(root: Path) -> str:
    codes = load(root, "contract/codes.json")
    return table(
        ["Code", "What it means", "What to do"],
        ([f"`{code}`", row["meaning"], TO_DO[code]] for code, row in codes.items()),
    )


def _caller(root: Path) -> str:
    return f"```yaml\n{(root / 'examples' / EXAMPLE).read_text(encoding='utf-8')}```\n"


def _on_tag(root: Path) -> str:
    return f"```yaml\non:\n{ON_TAG}  pull_request:\n```\n"


BLOCKS: dict[str, Callable[[Path], str]] = {
    "caller": _caller,
    "on-tag": _on_tag,
    "inputs": _inputs,
    "outputs": _outputs,
    "jobs": _jobs,
    "lines": _lines,
    "local": _local,
    "codes": _codes,
}


def rendered(root: Path) -> str:
    readme = (root / "README.md").read_text(encoding="utf-8")
    return _BLOCK.sub(
        lambda block: f"{block[1]}{BLOCKS[block[2]](root)}{block[3]}", readme
    )


def readme_problems(root: Path) -> Iterator[str]:
    codes = load(root, "contract/codes.json").keys()
    if codes != TO_DO.keys():
        differ = ", ".join(sorted(codes ^ TO_DO.keys()))
        yield f"check_repo.py's TO_DO and contract/codes.json differ in {differ}."
        return
    readme = (root / "README.md").read_text(encoding="utf-8")
    if sorted(name for _, name, _ in _BLOCK.findall(readme)) != sorted(BLOCKS):
        yield f"README.md does not hold each of {', '.join(BLOCKS)} once."
    elif readme != rendered(root):
        yield "README.md is out of date. Run .venv/bin/python scripts/check_repo.py --write."


def problems(root: Path = ROOT) -> list[str]:
    checks = (
        workflow_problems,
        ci_problems,
        publish_problems,
        example_problems,
        readme_problems,
    )
    return [problem for check in checks for problem in check(root)]


def write(root: Path = ROOT) -> None:
    for name in VARIANTS:
        (root / "examples" / name).write_text(example(root, name), encoding="utf-8")
    text = rendered(root)
    (root / "README.md").write_text(text, encoding="utf-8")


def main(argv: list[str]) -> int:
    if argv == ["--write"]:
        write()
    found = problems()
    print("\n".join(found) or "The repository's files agree.")
    return bool(found)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
