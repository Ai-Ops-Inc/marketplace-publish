"""Write and check the locks the Build job installs.

    lock.py add 1.x 1.3.4        lock a builder for a Koios line
    lock.py verify               check every lock against PyPI and OSV
    lock.py verify --offline     check only that the files agree with each other
    lock.py matrix               the locks, as the matrix of a CI job
    lock.py fixtures 1.x 1.3.3   build tests/fixtures as the Build job does

A lock is a folder, ``locks/koios-<line>/<builder>/``, of three files:

- ``builder.txt`` is what the builder runs on: itself, pip and their dependencies.
  Its SHA-256 stands for the whole lock in ``lines.json``, because its first lines
  carry the hashes of the other two.
- ``platform.txt`` is every package that builder says Koios carries, at Koios's
  version, except those PyPI has no wheel of.
- ``imports.json`` says which of those packages a top-level import is.

Everything in a lock was on PyPI before the builder was, so compiling it again
gives the same lock. For Ai-OPs's maintainers and CI; it never runs in a
publisher's repository. Run it with ``.venv/bin/python scripts/lock.py``.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import files
import plan
from build_inputs import Locked, canonical, locked_packages
from door import Refused
from packaging.version import Version
from run_build import BuildFailed, run_build

ROOT = Path(__file__).resolve().parent.parent
LOCKS = ROOT / "locks"
FIXTURES = ROOT / "tests" / "fixtures"
BUILDER = "koios-component-builder"
# Builders before this one leave the modules a component imports out of its
# library, and the portal refuses the file.
LIBRARY_FLOOR = Version("1.3.3")
# Koios's release of a package to PyPI, which PyPI checked when it took the file.
RELEASED_BY = {
    "kind": "GitHub",
    "repository": "Ai-Ops-Inc/koios",
    "workflow": "release-pypi.yml",
    "environment": "release",
}
# The C library of the ubuntu-24.04 runner, which decides the wheels it can take.
RUNNER = "x86_64-manylinux_2_39"
PYPI = "https://pypi.org"
OSV = "https://api.osv.dev/v1/querybatch"
TIMEOUT = 60

HEADER = """\
# {builder} {version} for Koios {line}, on Python {python}.
# Written by scripts/lock.py, whose check fails on a change by hand.
# before: {before}
# platform.txt: sha256:{platform}
# imports.json: sha256:{imports}
"""
_HEADER = re.compile(
    r"^# (before|platform\.txt|imports\.json): (?:sha256:)?(\S+)$", re.M
)


class Failed(Exception):
    """What is wrong with a lock, for a maintainer."""


# ── The network ────────────────────────────────────────────────────────


def fetch(url: str, body: Any = None) -> bytes:
    request = urllib.request.Request(
        url,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "marketplace-publish",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            return answer.read()
    except urllib.error.HTTPError as error:
        raise Failed(f"{url} answered {error.code}.") from None
    except (urllib.error.URLError, TimeoutError) as error:
        reason = getattr(error, "reason", error)
        raise Failed(f"{url} could not be reached: {reason}.") from None


def files_of(name: str, version: str) -> list[dict[str, Any]]:
    return json.loads(fetch(f"{PYPI}/pypi/{name}/{version}/json"))["urls"]


def compile_lock(
    requirements: str, constraints: str, python: str, before: str, *options: str
) -> str:
    """uv's hash-locked answer to ``requirements``, from wheels on PyPI before ``before``."""
    with tempfile.TemporaryDirectory() as folder:
        wanted, limits = Path(folder, "wanted.in"), Path(folder, "limits.txt")
        wanted.write_text(requirements, encoding="utf-8")
        limits.write_text(constraints, encoding="utf-8")
        command = [sys.executable, "-m", "uv", "pip", "compile", str(wanted)]
        command += ["--constraint", str(limits), "--python-version", python]
        command += ["--python-platform", RUNNER, "--only-binary", ":all:"]
        command += ["--exclude-newer", before, "--generate-hashes", "--no-config"]
        command += ["--no-annotate", "--no-header", "--quiet", *options]
        done = subprocess.run(command, capture_output=True, text=True, check=False)
    if done.returncode:
        raise Failed(f"uv could not compile the lock:\n{done.stderr.strip()}")
    return done.stdout


# ── A builder's wheel ──────────────────────────────────────────────────


@dataclass(frozen=True)
class Builder:
    """What a builder's wheel on PyPI says of itself."""

    version: str
    sha256: str
    # The first moment after its last file reached PyPI.
    before: str
    python: str
    # What Koios carries, by the names of the builder's platform_packages.json.
    platform: dict[str, str]


def builder_on_pypi(version: str) -> Builder:
    uploads = files_of(BUILDER, version)
    wheels = [f for f in uploads if f["filename"].endswith("-py3-none-any.whl")]
    if len(wheels) != 1:
        raise Failed(f"PyPI has {len(wheels)} wheels of {BUILDER} {version}, not one.")
    raw, sha256 = fetch(wheels[0]["url"]), wheels[0]["digests"]["sha256"]
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise Failed(f"{wheels[0]['filename']} is not the file PyPI's hash names.")
    with zipfile.ZipFile(io.BytesIO(raw)) as wheel:
        carried = json.loads(
            wheel.read("koios_component_builder/platform_packages.json")
        )
    last = max(datetime.fromisoformat(f["upload_time_iso_8601"]) for f in uploads)
    return Builder(
        version=version,
        sha256=sha256,
        before=(last.replace(microsecond=0) + timedelta(seconds=1)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        python=carried["python_version"],
        platform=carried["packages"],
    )


def check_attestation(name: str, version: str, hashes: Iterable[str]) -> None:
    """PyPI's record that Koios's own release published each wheel the lock takes."""
    wheels = [
        f
        for f in files_of(name, version)
        if f["filename"].endswith(".whl") and f["digests"]["sha256"] in hashes
    ]
    if not wheels:
        raise Failed(f"PyPI has no wheel of {name} {version} that the lock names.")
    for wheel in wheels:
        file = wheel["filename"]
        try:
            found = json.loads(
                fetch(f"{PYPI}/integrity/{name}/{version}/{file}/provenance")
            )
        except Failed as failed:
            raise Failed(f"PyPI gave no attestation for {file}. {failed}") from None
        if not any(
            RELEASED_BY.items() <= bundle["publisher"].items()
            and any(
                _names(a, file, wheel["digests"]["sha256"])
                for a in bundle["attestations"]
            )
            for bundle in found["attestation_bundles"]
        ):
            raise Failed(
                f"{file} is not attested by {RELEASED_BY['repository']}'s "
                f"{RELEASED_BY['workflow']}, so it may not be Ai-OPs's file."
            )


def _names(attestation: dict[str, Any], file: str, sha256: str) -> bool:
    statement = json.loads(base64.b64decode(attestation["envelope"]["statement"]))
    return {"name": file, "digest": {"sha256": sha256}} in statement["subject"]


def check_advisories(packages: Iterable[Locked]) -> None:
    """Fails on a package OSV calls malicious, and prints every other advisory.

    The versions are Koios's, so a lock cannot leave one with a vulnerability, and
    a build has nothing that one would give away.
    """
    packages = list(packages)
    queries = [
        {"package": {"name": p.name, "ecosystem": "PyPI"}, "version": p.version}
        for p in packages
    ]
    answers = json.loads(fetch(OSV, {"queries": queries})).get("results", [])
    if len(answers) != len(packages):
        raise Failed(f"OSV answered for {len(answers)} of {len(packages)} packages.")
    if any("next_page_token" in (answer or {}) for answer in answers):
        raise Failed("OSV's answer has more pages, which lock.py does not read.")
    malicious = []
    for package, answer in zip(packages, answers, strict=True):
        ids = [v["id"] for v in (answer or {}).get("vulns", [])]
        named = f"{package.name} {package.version}"
        malicious += [f"{named} ({i})" for i in ids if i.startswith("MAL-")]
        if known := [i for i in ids if not i.startswith("MAL-")]:
            print(f"::warning::{named} has {', '.join(known)} on osv.dev.")
    if malicious:
        raise Failed(
            f"OSV lists as malicious: {', '.join(malicious)}. Take it out of the lock."
        )


# ── What a package is imported as ──────────────────────────────────────


def imported_as(record: str) -> set[str]:
    """The top-level modules a wheel's RECORD installs."""
    found = set()
    for row in csv.reader(io.StringIO(record)):
        top, _, rest = (row[0] if row else "").partition("/")
        if not rest:
            top, dot, suffix = top.partition(".")
            if not dot or not suffix.endswith(("py", "so")):
                continue
        elif not rest.endswith((".py", ".so")):
            continue
        if top.isidentifier() and top not in sys.stdlib_module_names:
            found.add(top)
    return found


def imports_of(platform: str, python: str) -> dict[str, list[str]]:
    """Each top-level import of the packages in ``platform.txt``, with the packages that provide it."""
    found: dict[str, list[str]] = {}
    with tempfile.TemporaryDirectory() as folder:
        lock, target = Path(folder, "platform.txt"), Path(folder, "installed")
        lock.write_text(platform, encoding="utf-8")
        command = [
            sys.executable,
            "-m",
            "uv",
            "pip",
            "install",
            "--requirement",
            str(lock),
        ]
        command += ["--target", str(target), "--no-deps", "--require-hashes", "--quiet"]
        command += ["--only-binary", ":all:", "--no-config", "--python-version", python]
        subprocess.run([*command, "--python-platform", RUNNER], check=True)
        for info in sorted(target.glob("*.dist-info")):
            metadata = (info / "METADATA").read_text(encoding="utf-8", errors="replace")
            name = re.search(r"^Name: (\S+)", metadata, re.M)
            if name is None:
                raise Failed(f"{info.name} has no name.")
            for top in imported_as((info / "RECORD").read_text(encoding="utf-8")):
                found.setdefault(top, []).append(canonical(name[1]))
    return {top: sorted(names) for top, names in sorted(found.items())}


# ── The table and its folders ──────────────────────────────────────────


def as_json(content: Any) -> str:
    return json.dumps(content, indent=2) + "\n"


def read_table(locks: Path = LOCKS) -> dict[str, Any]:
    return json.loads((locks / "lines.json").read_text(encoding="utf-8"))


def every_lock(table: dict[str, Any]) -> Iterator[tuple[str, str]]:
    for line, row in table["lines"].items():
        for builder in row["builders"]:
            yield line, builder


def header_of(builder_txt: str) -> dict[str, str]:
    return dict(_HEADER.findall(builder_txt))


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def problems(locks: Path = LOCKS) -> list[str]:
    """How the table, its folders and the files in them disagree."""
    table = read_table(locks)
    found = []
    if table["latest"] not in table["lines"]:
        found.append(
            f"lines.json's latest, {table['latest']}, is not one of its lines."
        )
    listed = {f"koios-{line}/{builder}" for line, builder in every_lock(table)}
    present = {
        p.parent.relative_to(locks).as_posix() for p in locks.glob("*/*/builder.txt")
    }
    found += [
        f"locks/{name} is not in lines.json." for name in sorted(present - listed)
    ]
    for line, row in table["lines"].items():
        if row["builder"] not in row["builders"]:
            found.append(
                f"Koios {line} builds with {row['builder']}, which it does not lock."
            )
        for builder, sha256 in row["builders"].items():
            where = f"locks/koios-{line}/{builder}"
            if "KCL" in row["kinds"] and Version(builder) < LIBRARY_FLOOR:
                found.append(
                    f"{where} is older than {LIBRARY_FLOOR}, and Koios {line} builds a .kcl."
                )
            if f"koios-{line}/{builder}" not in present:
                found.append(f"{where} has no builder.txt.")
                continue
            found += [
                f"{where}: {problem}"
                for problem in _folder_problems(
                    locks / f"koios-{line}" / builder, sha256
                )
            ]
    return found


def _folder_problems(folder: Path, sha256: str) -> Iterator[str]:
    if sha256_of(folder / "builder.txt") != sha256:
        yield "builder.txt is not the file lines.json's hash names."
    text = (folder / "builder.txt").read_text(encoding="utf-8")
    header = header_of(text)
    for name in ("platform.txt", "imports.json"):
        if sha256_of(folder / name) != header.get(name):
            yield f"{name} is not the file builder.txt's hash names."
    installed = locked_packages(text)
    platform = locked_packages((folder / "platform.txt").read_text(encoding="utf-8"))
    if (own := installed.get(BUILDER)) is None or own.version != folder.name:
        yield f"builder.txt does not lock {BUILDER} {folder.name}."
    for name, package in installed.items():
        if name in platform and platform[name].version != package.version:
            yield f"the builder runs with {name} {package.version}, not Koios's version."
    named = json.loads((folder / "imports.json").read_text(encoding="utf-8"))
    known = platform.keys() | named["no_wheel"].keys()
    for name in sorted(
        {n for names in named["imports"].values() for n in names} - known
    ):
        yield f"imports.json names {name}, which platform.txt does not lock."


# ── The commands ───────────────────────────────────────────────────────


def compile_builder(builder: Builder) -> str:
    return compile_lock(
        f"{BUILDER}=={builder.version}\npip\n",
        "".join(f"{name}=={version}\n" for name, version in builder.platform.items()),
        builder.python,
        builder.before,
    )


def compile_platform(builder: Builder, no_wheel: Iterable[str]) -> str:
    left_out = set(no_wheel)
    wanted = "".join(
        f"{name}=={version}\n"
        for name, version in builder.platform.items()
        if canonical(name) not in left_out
    )
    return compile_lock(wanted, "", builder.python, builder.before, "--no-deps")


def has_wheel(pin: str, builder: Builder) -> bool:
    try:
        compile_lock(pin, "", builder.python, builder.before, "--no-deps")
    except Failed:
        return False
    return True


def write_lock(folder: Path, line: str, builder: Builder) -> None:
    no_wheel = {
        canonical(name): version
        for name, version in builder.platform.items()
        if not has_wheel(f"{name}=={version}\n", builder)
    }
    platform = compile_platform(builder, no_wheel)
    imports = imports_of(platform, builder.python)
    # With no wheel to read, its name is the best guess at its import.
    imports |= {name.replace("-", "_"): [name] for name in no_wheel}
    folder.mkdir(parents=True)
    (folder / "platform.txt").write_text(platform, encoding="utf-8")
    (folder / "imports.json").write_text(
        as_json({"imports": dict(sorted(imports.items())), "no_wheel": no_wheel}),
        encoding="utf-8",
    )
    header = HEADER.format(
        builder=BUILDER,
        version=builder.version,
        line=line,
        python=builder.python,
        before=builder.before,
        platform=sha256_of(folder / "platform.txt"),
        imports=sha256_of(folder / "imports.json"),
    )
    (folder / "builder.txt").write_text(
        header + compile_builder(builder), encoding="utf-8"
    )


def add(args: argparse.Namespace) -> None:
    table = read_table()
    if args.line not in table["lines"]:
        raise Failed(
            f"lines.json has no line {args.line}. Add it with its kinds and Python first."
        )
    row = table["lines"][args.line]
    folder = LOCKS / f"koios-{args.line}" / args.builder
    if folder.exists():
        raise Failed(
            f"{folder.relative_to(ROOT)} exists. A lock is never written again."
        )
    if "KCL" in row["kinds"] and Version(args.builder) < LIBRARY_FLOOR:
        raise Failed(
            f"A line that builds a .kcl takes no builder before {LIBRARY_FLOOR}."
        )
    builder = builder_on_pypi(args.builder)
    if builder.python != row["python"]:
        raise Failed(
            f"The builder is for Python {builder.python}, and the line for {row['python']}."
        )
    with tempfile.TemporaryDirectory() as made:
        lock = Path(made, args.builder)
        write_lock(lock, args.line, builder)
        check_koios_packages(lock)
        if args.without_osv:
            print("::warning::OSV was not asked. lock.py verify asks it in CI.")
        else:
            check_advisories(everything_in(lock))
        shutil.copytree(lock, folder)
    row["builders"][args.builder] = sha256_of(folder / "builder.txt")
    row["builder"] = max(row["builders"], key=Version)
    (LOCKS / "lines.json").write_text(as_json(table), encoding="utf-8")
    print(
        f"Wrote {folder.relative_to(ROOT)}. Koios {args.line} builds with {row['builder']}."
    )


def everything_in(folder: Path) -> list[Locked]:
    found = locked_packages((folder / "platform.txt").read_text(encoding="utf-8"))
    return [
        *(
            found
            | locked_packages((folder / "builder.txt").read_text(encoding="utf-8"))
        ).values()
    ]


def check_koios_packages(folder: Path) -> None:
    for package in everything_in(folder):
        if canonical(package.name).startswith("koios"):
            check_attestation(package.name, package.version, package.hashes)


def check_against_pypi(folder: Path, line: str, python: str) -> None:
    """The lock is the one ``add`` would write now, from what PyPI holds."""
    builder = builder_on_pypi(folder.name)
    if builder.python != python:
        raise Failed(
            f"The builder is for Python {builder.python}, and lines.json says {python}."
        )
    text = (folder / "builder.txt").read_text(encoding="utf-8")
    if header_of(text).get("before") != builder.before:
        raise Failed(f"builder.txt's date is not {builder.before}, the builder's own.")
    no_wheel = json.loads((folder / "imports.json").read_text(encoding="utf-8"))[
        "no_wheel"
    ]
    platform = (folder / "platform.txt").read_text(encoding="utf-8")
    for name, kept, now in (
        ("builder.txt", text, compile_builder(builder)),
        ("platform.txt", platform, compile_platform(builder, no_wheel)),
    ):
        if locked_packages(kept) != locked_packages(now):
            raise Failed(f"{name} is not what PyPI's files give for Koios {line}.")


def verify(args: argparse.Namespace) -> None:
    table, found = read_table(), problems()
    for line, version in [] if args.offline or found else every_lock(table):
        folder = LOCKS / f"koios-{line}" / version
        python = table["lines"][line]["python"]
        for check, *given in (
            (check_against_pypi, folder, line, python),
            (check_koios_packages, folder),
            (check_advisories, everything_in(folder)),
        ):
            try:
                check(*given)
            except Failed as failed:
                found.append(f"locks/koios-{line}/{version}: {failed}")
    if found:
        raise Failed("\n".join(found))
    print(f"{len(list(every_lock(table)))} lock(s) hold.")


def matrix(args: argparse.Namespace) -> None:
    table = read_table()
    print(
        json.dumps(
            [
                {
                    "line": line,
                    "builder": builder,
                    "python": table["lines"][line]["python"],
                }
                for line, builder in every_lock(table)
            ]
        )
    )


def fixtures(args: argparse.Namespace) -> None:
    """Build each fixture from the entry Find would give, and take it as Publish would."""
    row = read_table()["lines"][args.line]
    for fixture in json.loads((FIXTURES / "fixtures.json").read_text(encoding="utf-8")):
        if fixture["kind"].upper() not in row["kinds"]:
            continue
        checkout = FIXTURES / fixture["repository"]
        entry = plan.build_entry(as_linked(fixture, row, args), 1, checkout)
        with tempfile.TemporaryDirectory() as work:
            job = Path(work, "job")
            left = files.built(run_build(checkout, entry, job), {entry["id"]})
            file = files.only_file(left[entry["id"]], entry["extension"])
            told = (job / "outputs").read_text(encoding="utf-8")
            if told != f"file={files.hashed(file)}\n":
                raise Failed(f"{fixture['repository']}: Build says of its file {told}")
            if file.name != fixture["file"]:
                raise Failed(f"{fixture['repository']} built {file.name}.")
            check_fixture(fixture, file, args.builder, row)
            if args.keep:
                args.keep.mkdir(parents=True, exist_ok=True)
                shutil.copy(file, args.keep)
        print(f"{fixture['repository']}: built {fixture['file']}")


def as_linked(
    fixture: dict[str, Any], row: dict[str, Any], args: argparse.Namespace
) -> dict[str, Any]:
    """What the portal's plan says of a listing linked to the fixture."""
    return {
        "listing": {
            "title": fixture["repository"],
            "slug": fixture["repository"],
            "kind": fixture["kind"].upper(),
            "extension": f".{fixture['kind']}",
        },
        "folder": fixture["folder"],
        "plan": {
            "build": {
                "line": args.line,
                "builder": args.builder,
                "python": row["python"],
                "lock_sha256": row["builders"][args.builder],
                "name": fixture.get("name", ""),
                "stack_platforms": row["stack_platforms"],
            }
        },
    }


def check_fixture(
    fixture: dict[str, Any], file: Path, builder: str, row: dict[str, Any]
) -> None:
    with zipfile.ZipFile(file) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        names = set(archive.namelist())
        for wheel in [n for n in names if n.endswith(".whl") and "/" not in n]:
            with zipfile.ZipFile(io.BytesIO(archive.read(wheel))) as own:
                names.update(own.namelist())
    build = manifest.get("build_info", manifest)
    if build["builder_version"] != builder or not build["python_version"].startswith(
        row["python"]
    ):
        raise Failed(
            f"{file.name} says it was built with {build['builder_version']} on "
            f"Python {build['python_version']}."
        )
    for start in fixture["holds"]:
        if not any(name.startswith(start) for name in names):
            raise Failed(f"{file.name} does not hold {start}.")
    for start in fixture["leaves_out"]:
        if any(name.startswith(start) for name in names):
            raise Failed(f"{file.name} holds {start}, which it should leave out.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for run in (add, verify, matrix, fixtures):
        command = commands.add_parser(run.__name__)
        command.set_defaults(run=run)
        if run in (add, fixtures):
            command.add_argument("line", help="The Koios line, such as 1.x")
            command.add_argument("builder", help="The builder's version")
    commands.choices["add"].add_argument(
        "--without-osv", action="store_true", help="Where OSV cannot be reached"
    )
    commands.choices["verify"].add_argument("--offline", action="store_true")
    commands.choices["fixtures"].add_argument(
        "--keep", type=Path, help="Copy each file here"
    )
    args = parser.parse_args(argv)
    try:
        args.run(args)
    except (Failed, BuildFailed, Refused) as failed:
        print(failed, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
