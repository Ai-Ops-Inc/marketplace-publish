"""The files Publish takes from the builds and reads from the repository, whoever wrote them."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import files
import pytest
from door import Refused


def write(root: Path, *paths: str) -> Path:
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(b"file")
    return root


@pytest.mark.parametrize(
    ("left", "expected"),
    [
        # Several artifacts, each in a folder of its name.
        (
            ["marketplace-1-a/1-a/a.kcl", "marketplace-2-b/2-b/b.kcl"],
            {"1-a": "marketplace-1-a/1-a/a.kcl", "2-b": "marketplace-2-b/2-b/b.kcl"},
        ),
        # The run's only artifact, unpacked without one.
        (["2-b/b.kcl"], {"2-b": "2-b/b.kcl"}),
        ([], {}),
    ],
)
def test_each_file_is_the_listing_s_whose_id_its_folder_has(
    tmp_path: Path, left: list[str], expected: dict[str, str]
) -> None:
    found = files.built(write(tmp_path, *left), {"1-a", "2-b"})
    taken = {id: files.only_file(folder, ".kcl") for id, folder in found.items()}
    assert taken == {id: tmp_path / path for id, path in expected.items()}


@pytest.mark.parametrize(
    "left",
    [
        ["marketplace-1-a/1-a/a.kcl", "marketplace-3-c/3-c/c.kcl"],
        ["3-c/c.kcl"],
        # One artifact with two listings' folders.
        ["1-a/a.kcl", "2-b/b.kcl"],
        ["1-a/a.kcl", "loose.kcl"],
        ["1-a"],
    ],
)
def test_an_artifact_the_plan_does_not_name_is_refused(
    tmp_path: Path, left: list[str]
) -> None:
    with pytest.raises(Refused) as refused:
        files.built(write(tmp_path, *left), {"1-a", "2-b"})
    assert refused.value.code == "BUILD_OUTPUT"


def test_an_artifact_s_folder_is_not_a_link(tmp_path: Path) -> None:
    write(tmp_path, "elsewhere/a.kcl")
    (tmp_path / "built").mkdir()
    (tmp_path / "built" / "1-a").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(Refused):
        files.built(tmp_path / "built", {"1-a"})


def linked(root: Path) -> None:
    (root / "a.kcl").symlink_to("/etc/hostname")


def piped(root: Path) -> None:
    os.mkfifo(root / "a.kcl")


@pytest.mark.parametrize(
    "leave",
    [
        lambda root: None,
        lambda root: write(root, "a.kcl", "b.kcl"),
        lambda root: write(root, "a.kcl", ".hidden"),
        lambda root: write(root, "a.kpl"),
        lambda root: write(root, "a.kcl/a.kcl"),
        linked,
        piped,
    ],
    ids=["nothing", "two", "hidden", "another kind", "a folder", "a link", "a pipe"],
)
def test_a_build_leaves_exactly_one_regular_file(tmp_path: Path, leave) -> None:
    leave(tmp_path)
    with pytest.raises(Refused) as refused:
        files.only_file(tmp_path, ".kcl")
    assert refused.value.code == "BUILD_OUTPUT"


def test_nothing_outside_the_repository_is_read(tmp_path: Path) -> None:
    write(tmp_path, "secret/LICENSE", "secret/model.onnx", "source/real/model.onnx")
    source = tmp_path / "source"
    (source / "linked").symlink_to(tmp_path / "secret")
    (source / "LICENSE").symlink_to(tmp_path / "secret/LICENSE")
    (source / "real" / "LICENSE").symlink_to(tmp_path / "secret/LICENSE")

    for folder in ("linked", "../secret", str(tmp_path / "secret"), "real/../linked"):
        assert files.inside(source, folder) is None
        assert files.committed(source, folder, ".onnx") == []
    assert files.license_of(source, "linked") is None
    assert files.license_of(source, "real") is None
    assert files.committed(source, "real", ".onnx") == ["real/model.onnx"]


def test_the_license_is_the_folder_s_or_else_the_repository_s(tmp_path: Path) -> None:
    write(tmp_path, "lib/README.md", "own/src/x.py")
    (tmp_path / "LICENSE").write_text("Apache")
    (tmp_path / "own" / "license.txt").write_bytes(b"\xff" + b"MIT" * 100_000)

    assert files.license_of(tmp_path, "lib") == {"path": "LICENSE", "text": "Apache"}
    assert files.license_of(tmp_path, "gone") == {"path": "LICENSE", "text": "Apache"}
    own = files.license_of(tmp_path, "own")
    assert own is not None
    assert (own["path"], own["text"][:4]) == ("own/license.txt", "�MIT")
    assert len(own["text"]) == 65_536


def test_a_file_says_its_version_and_package_or_nothing(tmp_path: Path) -> None:
    def made(name: str, manifest: str) -> Path:
        with zipfile.ZipFile(tmp_path / name, "w") as archive:
            archive.writestr("manifest.json", manifest)
        return tmp_path / name

    library = {"library": {"name": "acme-tools", "version": "1.2.0"}}
    assert files.identity(made("a.kcl", json.dumps(library))) == ("1.2.0", "acme_tools")
    package = {"name": "bacnet-ip", "version": "2.0.0"}
    assert files.identity(made("a.kpl", json.dumps(package))) == ("2.0.0", "bacnet-ip")
    for broken in ("[]", "{", '{"library": 3}', "[" * 100_000):
        assert files.identity(made("b.kcl", broken)) == ("", "")
    write(tmp_path, "c.kcl", "model.onnx")
    assert files.identity(tmp_path / "c.kcl") == ("", "")
    assert files.identity(tmp_path / "model.onnx") == ("", "")
