"""The development tools run in CI and before a release, so nothing unpinned is part of one."""

from __future__ import annotations

import hashlib
import io
import tarfile
import tomllib

import install_tools
import pytest


def test_no_tool_is_built_from_source() -> None:
    lock = tomllib.loads((install_tools.ROOT / "uv.lock").read_text("utf-8"))
    project = tomllib.loads((install_tools.ROOT / "pyproject.toml").read_text("utf-8"))
    tools = [p for p in lock["package"] if p["source"] != {"virtual": "."}]
    assert tools
    assert [p["name"] for p in tools if not p.get("wheels")] == []
    assert project["tool"]["uv"]["no-build"] is True


def test_actionlint_is_the_file_its_hash_names() -> None:
    made = io.BytesIO()
    with tarfile.open(fileobj=made, mode="w:gz") as archive:
        member = tarfile.TarInfo("actionlint")
        member.size = 7
        archive.addfile(member, io.BytesIO(b"program"))
    raw = made.getvalue()
    sha256 = hashlib.sha256(raw).hexdigest()
    assert install_tools.actionlint(raw, sha256) == b"program"
    with pytest.raises(SystemExit, match="not " + "0" * 64):
        install_tools.actionlint(raw, "0" * 64)
