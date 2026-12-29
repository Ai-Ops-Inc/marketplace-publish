"""The files a run reads: what the builds left, and what the publisher's repository holds.

Both are written by people Ai-OPs does not know, so nothing here follows a
link, leaves its folder or runs what it reads.
"""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from collections.abc import Collection
from pathlib import Path, PurePosixPath
from typing import Any

from door import Refused

ARTIFACT_PREFIX = "marketplace-"
LICENSE_NAMES = ("LICENSE", "LICENCE", "COPYING")  # codespell:ignore licence
LICENSE_CHARS = 64 * 1024
MANIFEST_BYTES = 4 * 1024 * 1024
LFS_POINTER = b"version https://git-lfs.github.com/spec/"


def inside(root: Path, relative: str) -> Path | None:
    """What ``relative`` names under ``root``; None when that is nothing, passes a link or leaves it."""
    found = root
    for part in PurePosixPath(relative).parts:
        found = found / part
        if part in ("..", "/") or os.path.islink(found) or not os.path.exists(found):
            return None
    return found


def _regular(folder: Path) -> list[Path]:
    """The files directly in the folder, by name, without links."""
    return sorted(p for p in folder.iterdir() if p.is_file() and not p.is_symlink())


def built(root: Path, ids: Collection[str]) -> dict[str, Path]:
    """The folder each build left, by the listing's id in the plan; refused when an artifact is not the plan's.

    ``download-artifact`` gives each of several artifacts a folder of its name,
    and unpacks a lone one with none. So each holds one folder named by its id.
    """
    entries = sorted(root.iterdir()) if root.is_dir() else []
    found: dict[str, Path] = {}
    strangers: list[str] = []
    for entry in entries:
        name = entry.name.removeprefix(ARTIFACT_PREFIX)
        lone = name == entry.name
        if (
            name not in ids
            or not entry.is_dir()
            or entry.is_symlink()
            or (lone and len(entries) > 1)
        ):
            strangers.append(entry.name)
            continue
        own = entry / name
        nested = not lone and list(entry.iterdir()) == [own]
        found[name] = own if nested and own.is_dir() and not own.is_symlink() else entry
    if strangers:
        raise Refused(
            "BUILD_OUTPUT",
            f"The run holds {', '.join(strangers[:5])}, which no build of the plan left. No "
            f"other job of the run may name its artifact {ARTIFACT_PREFIX} and something.",
        )
    return found


def only_file(folder: Path, extension: str) -> Path:
    """The one file a build left."""
    held = sorted(folder.iterdir())
    regular = _regular(folder)
    if len(held) != 1 or regular != held or not held[0].name.endswith(extension):
        names = ", ".join(path.name for path in held[:5]) or "nothing"
        raise Refused(
            "BUILD_OUTPUT", f"The build left {names}, not one {extension} file."
        )
    return held[0]


def hashed(path: Path) -> str:
    """The file's hash and name, as the Build job's sha256sum writes them."""
    with path.open("rb") as file:
        return f"{hashlib.file_digest(file, 'sha256').hexdigest()}  {path.name}"


def committed(source: Path, folder: str, extension: str) -> list[str]:
    """The files of the kind in the listing's folder, by their paths in the repository."""
    where = inside(source, folder)
    if where is None or not where.is_dir():
        return []
    return [
        path.relative_to(source).as_posix()
        for path in _regular(where)
        if path.name.lower().endswith(extension)
    ]


def is_lfs_pointer(path: Path) -> bool:
    """Whether the checkout holds Git LFS's note of the file and not the file."""
    with path.open("rb") as file:
        return file.read(len(LFS_POINTER)) == LFS_POINTER


def license_of(source: Path, folder: str) -> dict[str, str] | None:
    """The LICENSE of the listing's folder, or else of the repository's root."""
    for relative in dict.fromkeys((folder, "")):
        where = inside(source, relative)
        if where is None or not where.is_dir():
            continue
        for path in _regular(where):
            if path.name.upper().split(".")[0] in LICENSE_NAMES:
                with path.open(encoding="utf-8", errors="replace") as file:
                    text = file.read(LICENSE_CHARS)
                # A UTF-16 file reads as every other character NUL, which the portal
                # drops and JSON writes in six bytes.
                text = text.replace("\0", "")
                return {"path": path.relative_to(source).as_posix(), "text": text}
    return None


def identity(path: Path) -> tuple[str, str]:
    """The version and package a .kcl or .kpl says it is, or blanks. The portal reads them again itself."""
    try:
        with zipfile.ZipFile(path) as archive, archive.open("manifest.json") as file:
            manifest: Any = json.loads(file.read(MANIFEST_BYTES))
        if path.suffix.lower() == ".kcl":
            library = manifest["library"]
            return str(library["version"]), str(library["name"]).replace("-", "_")
        if path.suffix.lower() == ".kpl":
            return str(manifest["version"]), str(manifest["name"])
    except Exception:
        # A file made to break the reader breaks it in many ways, and none is the run's to judge.
        pass
    return "", ""
