"""Work out what the Build job installs for one listing, without running the repository's files.

``read`` writes ``requirements.txt`` and ``constraints.txt``. A component library
gets the ``dependencies`` its ``__init__.py`` lists, the packages Koios carries
that its modules import (the lock's ``imports.json`` says which package an import
is), and its ``build-requirements.txt``. A stack gets its ``requirements.txt``,
with the files of its own folder that it includes. The constraints are the
versions Koios and the builder run with.

``pin`` reads pip's report of what it chose for them and writes ``install.txt``,
where each wheel has a SHA-256: the lock's for a package Koios carries, and the
one PyPI gave for any other. It lists them in the run's summary.

Each requirement is written out again from the parts read here, so pip never
reads a line of the repository's. Only a name, extras, versions and a marker are
taken. A pip option, an include outside a stack's folder, an editable install, a
direct reference, a URL or a path is refused, because pip runs code from a
source archive or a repository even when it is told to take only wheels.

It runs on the runner's Python with the standard library alone, as ``python -I``.
"""

from __future__ import annotations

import argparse
import ast
import json
import os.path
import re
import sys
import warnings
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# python3 -I leaves the script's own folder off the path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import runner

LOCKS = Path(__file__).resolve().parent.parent / "locks"
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_PROBLEMS = 20

# What Ai-OPs publishes on PyPI. Any other package of Koios's is part of its runtime,
# and whoever took the name on PyPI would be installed in its place.
PUBLISHED = frozenset({"koios-client", "koios-component-builder", "koios-model-utils"})
# The import and the package of that runtime whose names do not start with koios.
CAREL = frozenset({"carel", "carelsdk"})

_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_CLAUSE = r"(?:===|==|~=|!=|<=|>=|<|>) ?[A-Za-z0-9][A-Za-z0-9.!+*_-]*"
_CLAUSES = rf"{_CLAUSE}(?: ?, ?{_CLAUSE})*"
# No space inside a string: pip looks for options after each space of a line,
# quoted or not. No token starts another two, so a long marker cannot backtrack.
_MARKER = (
    r"(?:(?:python_version|python_full_version|os_name|sys_platform"
    r"|platform_(?:machine|python_implementation|release|system|version)"
    r"|implementation_(?:name|version)|and|or|in|not in"
    r"|===|==|~=|!=|<=|>=|<|>|[()]"
    r"|'[A-Za-z0-9_.+*!-]*'|\"[A-Za-z0-9_.+*!-]*\") ?)+"
)
_REQUIREMENT = re.compile(
    rf"(?P<name>{_NAME}) ?"
    rf"(?:\[ ?(?P<extras>{_NAME}(?: ?, ?{_NAME})*) ?\] ?)?"
    rf"(?:\( ?(?P<grouped>{_CLAUSES}) ?\)|(?P<versions>{_CLAUSES}))? ?"
    rf"(?:; ?(?P<marker>{_MARKER}))?"
)
_INCLUDE = re.compile(r"(-r|--requirement|-c|--constraint)(?:[ =] ?|(?<=-[rc]))(.+)")
_ARCHIVE = re.compile(
    r"\.(?:whl|zip|tar|tgz|tbz|txz|tlz|tar\.(?:gz|bz2|xz|lz|lzma))$", re.IGNORECASE
)
_LOCKED = re.compile(
    r"^([A-Za-z0-9._-]+)==(\S+)((?: \\\n    --hash=sha256:[0-9a-f]{64})+)$", re.M
)
_SHA256 = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.!+_-]*")

WHEELS_ONLY = (
    "The workflow installs only wheels from PyPI. Name the package and the versions it "
    "accepts, such as minimalmodbus>=2.1"
)
ATTACH = "build the file yourself and attach it to the release"


class Refused(Exception):
    """Why the listing cannot be built, for its publisher."""


@dataclass(frozen=True)
class Problem:
    path: str
    line: int
    sentence: str


@dataclass(frozen=True)
class Locked:
    name: str
    version: str
    hashes: tuple[str, ...]


@dataclass(frozen=True)
class Lock:
    """One builder's lock: what it installs, and what Koios carries beside it."""

    line: str
    builder: str
    installed: dict[str, Locked]
    platform: dict[str, Locked]
    # A top-level import to the packages that provide it.
    imports: dict[str, list[str]]
    # What Koios carries and PyPI has no wheel of, with its version.
    no_wheel: dict[str, str]


@dataclass
class Inputs:
    requirements: list[str] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # What was read and where, for the log.
    found: list[str] = field(default_factory=list)


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def is_koios_runtime(name: str) -> bool:
    """Whether a package or an import is Koios's own and not on PyPI. The builder goes by the same prefix."""
    name = canonical(name)
    return name in CAREL or (name.startswith("koios") and name not in PUBLISHED)


def existing(path: Path) -> Path | None:
    """The file or folder that a path leads to, through every link."""
    try:
        return path.resolve(strict=True)
    # RuntimeError is a loop of links, and ValueError a null byte.
    except (OSError, RuntimeError, ValueError):
        return None


def is_file(path: Path) -> bool:
    found = existing(path)
    return found is not None and found.is_file()


# ── The lock ───────────────────────────────────────────────────────────


def locked_packages(text: str) -> dict[str, Locked]:
    """The packages of a hash-locked requirements file, by canonical name."""
    return {
        canonical(name): Locked(name, version, tuple(_hashes(hashes)))
        for name, version, hashes in _LOCKED.findall(text)
    }


def _hashes(text: str) -> list[str]:
    return re.findall(r"sha256:([0-9a-f]{64})", text)


def read_lock(line: str, builder: str, locks: Path = LOCKS) -> Lock:
    folder = locks / f"koios-{line}" / builder
    if not folder.is_dir():
        raise Refused(
            f"This release of the workflow has no builder {builder} for Koios {line}."
        )
    named = json.loads((folder / "imports.json").read_text(encoding="utf-8"))
    return Lock(
        line=line,
        builder=builder,
        installed=locked_packages((folder / "builder.txt").read_text(encoding="utf-8")),
        platform=locked_packages((folder / "platform.txt").read_text(encoding="utf-8")),
        imports=named["imports"],
        no_wheel=named["no_wheel"],
    )


# ── Requirements ───────────────────────────────────────────────────────


def _shown(text: str) -> str:
    return text if len(text) <= 100 else f"{text[:100]}..."


def _refusal(text: str) -> str:
    """Why a line that is not a plain requirement is not taken."""
    shown = _shown(text)
    option = re.match(r"--?[A-Za-z][\w-]*", text) or re.search(
        r"(?<=\s)--[A-Za-z][\w-]*", text
    )
    if option and option[0] in ("-e", "--editable"):
        return f"{shown} is an editable install, which runs the package's own build. {WHEELS_ONLY}."
    if option:
        return f"The workflow takes no pip options, and this line has {option[0][:40]}. {WHEELS_ONLY}."
    if text.endswith("\\"):
        return (
            f"{shown} continues on the next line, and the workflow reads one requirement a line. "
            "Leave out hashes and other options."
        )
    if re.match(rf"{_NAME} ?(?:\[[^\]]*\])? ?@", text):
        return f"{shown} is a direct reference. {WHEELS_ONLY}."
    if "://" in text or re.match(r"(?:git|hg|svn|bzr)\+|file:", text, re.IGNORECASE):
        return f"{shown} is a URL. {WHEELS_ONLY}."
    if (
        re.match(r"[.~]", text)
        or re.search(r"[/\\]", text)
        or _ARCHIVE.search(text.partition(";")[0].rstrip())
    ):
        return f"{shown} is a path. {WHEELS_ONLY}."
    return f"{shown} is not a requirement the workflow can read. {WHEELS_ONLY}."


def requirement(text: str, lock: Lock) -> str:
    """One requirement written out from its parts, or Refused with why it is not taken."""
    text = " ".join(text.split())
    found = _REQUIREMENT.fullmatch(text)
    if found is None:
        raise Refused(_refusal(text))
    versions = (found["grouped"] or found["versions"] or "").replace(" ", "")
    # As pip gets it: it takes name.whl[extra] and name==1.0.zip for files.
    if _ARCHIVE.search(f"{found['name']}{versions}"):
        raise Refused(f"{_shown(text)} is a path. {WHEELS_ONLY}.")
    name = canonical(found["name"])
    if is_koios_runtime(name):
        raise Refused(
            f"{name} is part of Koios, and Ai-OPs does not publish it on PyPI. Leave it out. "
            f"If the build needs it, {ATTACH}."
        )
    if name in lock.no_wheel:
        raise Refused(
            f"{name} {lock.no_wheel[name]}, the version Koios {lock.line} carries, has no wheel "
            f"for its Python. The workflow installs only wheels, so {ATTACH}."
        )
    extras = f"[{found['extras'].replace(' ', '')}]" if found["extras"] else ""
    marker = f"; {found['marker'].strip()}" if found["marker"] else ""
    return f"{found['name']}{extras}{versions}{marker}"


class Listing:
    """The listing's folder in the checkout, and how its files are named to its publisher."""

    def __init__(self, source: Path, folder: str) -> None:
        self.source = source.resolve()
        found = existing(self.source / folder)
        if found is None or not found.is_relative_to(self.source) or not found.is_dir():
            raise Refused(f"The repository has no folder {folder} at this commit.")
        self.folder = found

    def name(self, path: Path) -> str:
        """The path from the repository's root."""
        return path.relative_to(self.source).as_posix()

    def read(self, path: Path) -> bytes:
        """A file's bytes, unless it is large or a link out of the repository."""
        found = existing(path)
        if (
            found is None
            or not found.is_relative_to(self.source)
            or not found.is_file()
        ):
            raise Refused(f"{self.name(path)} is not a file of the repository.")
        with found.open("rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise Refused(
                f"{self.name(path)} is larger than {MAX_FILE_BYTES // 1024**2} MB."
            )
        return raw


def read_requirements(
    listing: Listing, path: Path, lock: Lock, inputs: Inputs, *, includes: bool
) -> None:
    """A requirements file's lines; with ``includes``, also those of files in the folder it names."""
    pending, seen = [path], set[Path]()
    while pending:
        path = pending.pop(0)
        if path in seen:
            continue
        seen.add(path)
        where = listing.name(path)
        try:
            text = listing.read(path).decode("utf-8-sig")
        except UnicodeDecodeError:
            inputs.problems.append(Problem(where, 1, f"{path.name} is not UTF-8 text."))
            continue
        except Refused as refused:
            inputs.problems.append(Problem(where, 1, str(refused)))
            continue
        for number, raw in enumerate(text.splitlines(), start=1):
            line = " ".join(re.sub(r"(?:^|\s)#.*", "", raw).split())
            if not line:
                continue
            try:
                if include := _INCLUDE.fullmatch(line):
                    pending.append(_included(listing, path, include, allowed=includes))
                else:
                    inputs.requirements.append(requirement(line, lock))
                    inputs.found.append(f"{inputs.requirements[-1]}, from {where}")
            except Refused as refused:
                inputs.problems.append(Problem(where, number, str(refused)))


def _included(
    listing: Listing, path: Path, include: re.Match[str], *, allowed: bool
) -> Path:
    option, target = include.groups()
    shown = _shown(target)
    if option in ("-c", "--constraint"):
        raise Refused(
            f"The workflow takes no constraints file ({option} {shown}). Give the versions in "
            "the requirement itself."
        )
    if not allowed:
        raise Refused(
            f"{path.name} cannot include another file ({option} {shown}). List its packages here."
        )
    named = Path(os.path.normpath(path.parent / target))
    found = existing(named)
    if not (found or named).is_relative_to(listing.folder):
        raise Refused(
            f"{shown} is outside the stack's folder, which is all the workflow reads."
        )
    if found is None or not found.is_file():
        raise Refused(f"{shown} is not a file in the stack's folder.")
    return found


# ── A component library's source ───────────────────────────────────────


def _parse(listing: Listing, path: Path) -> ast.Module:
    raw = listing.read(path)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return ast.parse(raw)
    except SyntaxError as error:
        why = f"{error.msg}, line {error.lineno or 1}"
    except (ValueError, RecursionError, MemoryError):
        why = "it is damaged or nested too deeply"
    raise Refused(f"{listing.name(path)} cannot be read as Python: {why}.")


def _library_classes(module: ast.Module) -> Iterator[ast.ClassDef]:
    """The classes that are the library, as far as the file itself shows."""
    names = {"ComponentLibrary"}
    for node in module.body:
        if isinstance(node, ast.ImportFrom):
            names.update(a.asname for a in node.names if a.name in names and a.asname)
    for node in ast.walk(module):
        if not isinstance(node, ast.ClassDef):
            continue
        bases = {_called(base) for base in node.bases}
        assigned = {name for name, _ in _assigned(node)}
        if bases & names or "components" in assigned:
            names.add(node.name)
            yield node


def _assigned(node: ast.ClassDef) -> Iterator[tuple[str, ast.expr | ast.stmt]]:
    for statement in node.body:
        match statement:
            case ast.Assign(targets=targets, value=value):
                for target in targets:
                    if isinstance(target, ast.Name):
                        yield target.id, value
            case ast.AnnAssign(target=ast.Name(id=name), value=value) if (
                value is not None
            ):
                yield name, value
            case ast.AugAssign(target=ast.Name(id=name)):
                yield name, statement


def read_declared(
    listing: Listing, module: ast.Module, lock: Lock, inputs: Inputs
) -> None:
    where = listing.name(listing.folder / "__init__.py")
    for library in _library_classes(module):
        for name, value in _assigned(library):
            if name != "dependencies":
                continue
            if isinstance(value, ast.Constant) and value.value is None:
                continue
            items = value.elts if isinstance(value, ast.List | ast.Tuple) else [value]
            for item in items:
                if not (isinstance(item, ast.Constant) and isinstance(item.value, str)):
                    inputs.problems.append(
                        Problem(
                            where,
                            item.lineno,
                            f"{library.name}.dependencies has to be a list of plain strings, "
                            "because the workflow reads it without running the file.",
                        )
                    )
                    break
                try:
                    inputs.requirements.append(requirement(item.value, lock))
                    inputs.found.append(f"{inputs.requirements[-1]}, from {where}")
                except Refused as refused:
                    inputs.problems.append(Problem(where, item.lineno, str(refused)))


def _called(node: ast.expr) -> str:
    """The last part of a name, such as ComponentLibrary in ``builder.ComponentLibrary``."""
    match node:
        case ast.Attribute(attr=name) | ast.Name(id=name):
            return name
    return ""


def _imports(module: ast.Module) -> Iterator[ast.Import | ast.ImportFrom]:
    pending: list[ast.AST] = [module]
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Import | ast.ImportFrom):
            yield node
        elif isinstance(node, ast.If) and _called(node.test) == "TYPE_CHECKING":
            pending.extend(node.orelse)
        else:
            pending.extend(ast.iter_child_nodes(node))


def _modules(base: Path, dotted: list[str], names: Iterable[str]) -> Iterator[Path]:
    """The files Python may run to import ``names`` from ``dotted``, below ``base``."""
    for depth in range(1, len(dotted) + 1):
        yield base.joinpath(*dotted[:depth], "__init__.py")
    for parts in [dotted, *([*dotted, name] for name in names)]:
        if parts:
            yield base.joinpath(*parts[:-1], f"{parts[-1]}.py")
            yield base.joinpath(*parts, "__init__.py")


def read_imports(listing: Listing, module: ast.Module, lock: Lock) -> dict[str, str]:
    """Each package Koios carries that the library imports, one of its own by the import's name, and the module that does.

    From ``__init__.py`` through every module of the repository it reaches, as the
    builder's own import does. The builder puts the folder that holds the
    library's first on the path, so a module there comes before a package.
    """
    beside = listing.folder.parent if listing.folder != listing.source else None
    found: dict[str, str] = {}
    first = listing.folder / "__init__.py"
    pending, seen = [(first, module)], {first}
    while pending:
        path, tree = pending.pop()
        reached: list[Path] = []
        for node in _imports(tree):
            if isinstance(node, ast.ImportFrom) and node.level:
                base = path.parent
                for _ in range(node.level - 1):
                    base = base.parent
                if base.is_relative_to(listing.folder):
                    dotted = node.module.split(".") if node.module else []
                    reached += _modules(base, dotted, [a.name for a in node.names])
                continue
            if isinstance(node, ast.ImportFrom):
                wanted = [
                    ((node.module or "").split("."), [a.name for a in node.names])
                ]
            else:
                wanted = [(a.name.split("."), []) for a in node.names]
            for dotted, names in wanted:
                top = dotted[0]
                if top == listing.folder.name:
                    reached += _modules(listing.folder.parent, dotted, names)
                    continue
                if beside:
                    reached += _modules(beside, dotted, names)
                    if is_file(beside / top / "__init__.py") or is_file(
                        beside / f"{top}.py"
                    ):
                        continue
                ours = [canonical(top)] if is_koios_runtime(top) else []
                for package in ours or lock.imports.get(top, []):
                    found.setdefault(package, listing.name(path))
        for file in dict.fromkeys(reached):
            if file not in seen and is_file(file):
                seen.add(file)
                pending.append((file, _parse(listing, file)))
    return found


def read_library(listing: Listing, lock: Lock) -> Inputs:
    inputs = Inputs()
    init = listing.folder / "__init__.py"
    if not is_file(init):
        raise Refused(
            f"There is no {listing.name(init)}. A component library's folder has one, with its "
            "ComponentLibrary class."
        )
    module = _parse(listing, init)
    read_declared(listing, module, lock, inputs)
    for package, where in sorted(read_imports(listing, module, lock).items()):
        if is_koios_runtime(package):
            inputs.warnings.append(
                f"{where} imports {package}, which is part of Koios and not on PyPI, so the "
                f"workflow cannot install it. If the build needs it, {ATTACH}."
            )
            continue
        if package in lock.no_wheel:
            inputs.warnings.append(
                f"{where} imports {package}, which has no wheel for the Python of Koios "
                f"{lock.line}, so the workflow does not install it. If the build needs it, {ATTACH}."
            )
            continue
        inputs.requirements.append(package)
        inputs.found.append(f"{package}, which Koios carries, imported by {where}")
    extra = listing.folder / "build-requirements.txt"
    if os.path.lexists(extra):
        read_requirements(listing, extra, lock, inputs, includes=False)
    return inputs


def read_stack(listing: Listing, lock: Lock) -> Inputs:
    inputs = Inputs()
    path = listing.folder / "requirements.txt"
    if not is_file(path):
        raise Refused(f"There is no {listing.name(path)}. A stack is built from it.")
    read_requirements(listing, path, lock, inputs, includes=True)
    if not inputs.requirements and not inputs.problems:
        raise Refused(
            f"{listing.name(path)} names no packages, so there is no stack to build."
        )
    return inputs


# ── The two commands ───────────────────────────────────────────────────


def read(args: argparse.Namespace) -> int:
    lock = read_lock(args.line, args.builder)
    readers = {"kcl": read_library, "kps": read_stack}
    reader = readers.get(args.kind.lower())
    if reader is None:
        raise Refused(
            f"This release of the workflow does not build a .{args.kind} file."
        )
    inputs = reader(Listing(args.source, args.folder), lock)
    for at in inputs.problems[:MAX_PROBLEMS]:
        runner.error(f"{at.path}, line {at.line}: {at.sentence}")
    if (more := len(inputs.problems) - MAX_PROBLEMS) > 0:
        runner.log(f"{more} more lines cannot be taken.")
    if inputs.problems:
        return 1
    for warning in inputs.warnings:
        runner.warning(warning)
    runner.log(f"Beside koios-component-builder {args.builder}, the build needs:")
    for line in inputs.found or ["nothing"]:
        runner.log(line)
    args.out.mkdir(parents=True, exist_ok=True)
    pins = {**lock.platform, **lock.installed}
    _write(args.out / "requirements.txt", dict.fromkeys(inputs.requirements))
    _write(
        args.out / "constraints.txt", (f"{p.name}=={p.version}" for p in pins.values())
    )
    return 0


def _write(path: Path, lines: Iterable[str]) -> None:
    path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def chosen(report: dict[str, Any], lock: Lock) -> list[tuple[Locked, bool]]:
    """What pip chose, each with its hashes and whether they are the lock's."""
    known = {**lock.platform, **lock.installed}
    found = []
    for item in report["install"]:
        name, version = item["metadata"]["name"], item["metadata"]["version"]
        download = item["download_info"]
        sha256 = download.get("archive_info", {}).get("hashes", {}).get("sha256", "")
        named = re.fullmatch(_NAME, name) and _VERSION.fullmatch(version)
        wheel = (
            download["url"].partition("#")[0].endswith(".whl") and not item["is_direct"]
        )
        if not (named and wheel and _SHA256.fullmatch(sha256)):
            raise Refused(
                f"pip chose {name} {version}, which is not a wheel from PyPI."
            )
        if is_koios_runtime(name):
            raise Refused(
                f"pip chose {name} {version} for a package the library depends on. The name is "
                "one of Koios's own, and Ai-OPs does not publish it on PyPI."
            )
        locked = known.get(canonical(name))
        if locked and locked.version == version:
            found.append((locked, True))
        else:
            found.append((Locked(name, version, (sha256,)), False))
    return sorted(found, key=lambda each: canonical(each[0].name))


def pin(args: argparse.Namespace) -> int:
    lock = read_lock(args.line, args.builder)
    report = json.loads((args.out / "report.json").read_text(encoding="utf-8"))
    packages = chosen(report, lock)
    _write(
        args.out / "install.txt",
        (
            f"{p.name}=={p.version} " + " ".join(f"--hash=sha256:{h}" for h in p.hashes)
            for p, _ in packages
        ),
    )
    where = runner.markdown(args.folder or "the repository's root")
    builder = f"koios-component-builder {lock.builder}, locked for Koios {lock.line}"
    rows = [
        f"| {runner.markdown(p.name)} | {runner.markdown(p.version)} | "
        f"{'Koios' if ours else 'PyPI, for the library'} |"
        for p, ours in packages
    ]
    table = ["| Package | Version | From |", "| --- | --- | --- |", *rows]
    runner.summary(
        f"**The library in {where}** is built with {builder}"
        + (", and these wheels:" if rows else "."),
        "",
        *(table if rows else []),
        "",
    )
    for package, _ in packages:
        runner.log(f"{package.name} {package.version}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name, run in (("read", read), ("pin", pin)):
        command = commands.add_parser(name)
        command.set_defaults(run=run)
        command.add_argument(
            "--line", required=True, help="The Koios line, such as 1.x"
        )
        command.add_argument("--builder", required=True, help="The builder's version")
        command.add_argument(
            "--folder", required=True, help="The listing's; blank for the root"
        )
        command.add_argument(
            "--out", type=Path, required=True, help="Where the files go"
        )
        if run is read:
            command.add_argument("--kind", required=True, help="kcl or kps")
            command.add_argument(
                "--source", type=Path, required=True, help="The checkout"
            )
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except Refused as refused:
        runner.error(refused)
        return 1


if __name__ == "__main__":
    sys.exit(main())
