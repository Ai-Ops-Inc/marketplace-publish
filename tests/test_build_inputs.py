"""What the Build job installs, from files whoever owns the repository wrote."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import build_inputs
import pytest

SCRIPT = Path(build_inputs.__file__)
LOCK = ["--line", "1.x", "--builder", "1.3.3"]
LIBRARY = """\
from koios_component_builder import ComponentLibrary
class Acme(ComponentLibrary):
    components = []
"""

type Read = Callable[..., tuple[int, list[str], str]]


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A checkout, beside a file that is not the repository's."""
    (tmp_path / "secret.txt").write_text("minimalmodbus\n")
    source = tmp_path / "src" / "acme"
    source.mkdir(parents=True)
    return source


@pytest.fixture
def read(repository: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Read:
    """Writes the files into the repository and reads it: the exit code, what pip gets, the log."""

    def run(
        kind: str, files: dict[str, str | bytes], folder: str = "x"
    ) -> tuple[int, list[str], str]:
        for name, text in files.items():
            path = repository / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())
        given = ["--kind", kind, "--source", str(repository), "--folder", folder]
        out = tmp_path / "out"
        code = build_inputs.main(["read", *given, *LOCK, "--out", str(out)])
        wanted = out / "requirements.txt"
        lines = wanted.read_text().splitlines() if wanted.exists() else []
        return code, lines, capsys.readouterr().out

    return run


@pytest.mark.parametrize(
    ("line", "written"),
    [
        ("minimalmodbus", "minimalmodbus"),
        ("koios-client", "koios-client"),
        ("\ufeffminimalmodbus >= 2.1 , < 3  # meters", "minimalmodbus>=2.1,<3"),
        (
            "requests[socks, use_chardet] (>=2.31)",
            "requests[socks,use_chardet]>=2.31",
        ),
        (
            "foo~=1.0 ; python_version >= '3.10' and (os_name == \"posix\")",
            "foo~=1.0; python_version >= '3.10' and (os_name == \"posix\")",
        ),
    ],
)
def test_a_requirement_is_written_out_from_its_parts(
    read: Read, line: str, written: str
) -> None:
    assert read("kps", {"x/requirements.txt": line})[:2] == (0, [written])


@pytest.mark.parametrize(
    ("line", "why"),
    [
        ("--index-url https://example.com/simple", "no pip options"),
        ("-i https://example.com/simple", "no pip options"),
        ("-f ./wheels", "no pip options"),
        ("minimalmodbus --no-binary=:all:", "no pip options"),
        ('minimalmodbus; os_name == " --no-binary=:all: "', "no pip options"),
        ("minimalmodbus==2.1 --hash=sha256:00", "no pip options"),
        ("minimalmodbus \\", "continues on the next line"),
        ("-e .", "editable install"),
        ("--editable=git+https://example.com/x", "editable install"),
        ("minimalmodbus @ https://example.com/x.whl", "direct reference"),
        ("minimalmodbus@file:///etc/passwd", "direct reference"),
        ("https://example.com/x-1.0-py3-none-any.whl", "is a URL"),
        ("git+https://example.com/x", "is a URL"),
        (".", "is a path"),
        ("../other", "is a path"),
        ("wheels/x", "is a path"),
        ("x-1.0.tar.gz", "is a path"),
        ("minimalmodbus==1.0.zip", "is a path"),
        ("minimalmodbus (==1.0.zip)", "is a path"),
        ("minimalmodbus.whl[x]", "is a path"),
        ("minimalmodbus.tar.gz [x]", "is a path"),
        ("minimalmodbus==${GITHUB_TOKEN}", "can read"),
        ("minimalm\u043edbus", "can read"),
        ("x; " + "platform_in" * 60 + "%", "can read"),
        ("-c limits.txt", "no constraints file"),
        # Names of Koios's own that are free on PyPI, or taken there by someone else.
        ("Koios_Component.Engine", "part of Koios"),
        ("koios-modbus-sdk", "part of Koios"),
        ("CarelSDK", "part of Koios"),
        ("koios", "part of Koios"),
        ("netifaces", "no wheel"),
    ],
)
def test_a_line_pip_would_act_on_is_refused_where_it_stands(
    read: Read, line: str, why: str
) -> None:
    code, written, log = read("kps", {"x/requirements.txt": f"# meters\n{line}\n"})
    assert (code, written) == (1, [])
    assert log.startswith("::error::x/requirements.txt, line 2: ")
    assert why in log


def test_a_refused_line_starts_no_workflow_command(read: Read) -> None:
    lines = "::add-mask::x\nx%0A::warning::x\nx##[add-path]/x\nx\r::warning::x\n"
    _, _, log = read("kps", {"x/requirements.txt": lines})
    assert log.count("\n") == log.count("::error::x/requirements.txt, line ") == 4
    assert "%0A" not in log and "x%250A" in log


def test_a_stack_includes_files_of_its_own_folder(read: Read) -> None:
    files = {
        "x/requirements.txt": "-r more/a.txt\nminimalmodbus\n",
        "x/more/a.txt": "--requirement=../b.txt\npyserial\n",
        "x/b.txt": "-r requirements.txt\nrequests\n",
    }
    code, written, _ = read("kps", files)
    assert (code, sorted(written)) == (0, ["minimalmodbus", "pyserial", "requests"])


@pytest.mark.parametrize(
    ("target", "why"),
    [
        ("../b.txt", "outside the stack's folder"),
        ("../../../secret.txt", "outside the stack's folder"),
        ("/etc/passwd", "outside the stack's folder"),
        ("out.txt", "outside the stack's folder"),
        ("loop.txt", "not a file in the stack's folder"),
        ("missing.txt", "not a file in the stack's folder"),
        ("https://example.com/r.txt", "not a file in the stack's folder"),
        (".", "not a file in the stack's folder"),
        ("a\0b", "not a file in the stack's folder"),
        ("a" * 5000, "not a file in the stack's folder"),
    ],
)
def test_a_stack_includes_nothing_else(
    read: Read, repository: Path, target: str, why: str
) -> None:
    (repository / "x").mkdir()
    (repository / "x" / "out.txt").symlink_to(repository.parent.parent / "secret.txt")
    (repository / "x" / "loop.txt").symlink_to("loop.txt")
    files = {"b.txt": "pyserial\n", "x/requirements.txt": f"-r {target}\n"}
    code, written, log = read("kps", files)
    assert (code, written) == (1, [])
    assert "::error::x/requirements.txt, line 1: " in log and why in log


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (b"\xff\xfem\0", "not UTF-8 text"),
        (b"a\n" * 1_100_000, "larger than 2 MB"),
        (b"# nothing\n", "names no packages"),
    ],
)
def test_a_stack_needs_a_file_of_requirements(
    read: Read, text: bytes, why: str
) -> None:
    code, _, log = read("kps", {"x/requirements.txt": text})
    assert code == 1 and why in log


def test_a_librarys_dependencies_are_read_and_its_code_is_not_run(
    read: Read, tmp_path: Path
) -> None:
    code, written, _ = read(
        "kcl",
        {
            "x/__init__.py": f"open({str(tmp_path / 'ran')!r}, 'w')\n{LIBRARY}"
            "    dependencies: list[str] = ['minimalmodbus>=2.1', 'CoolProp']\n"
        },
    )
    assert (code, written) == (0, ["minimalmodbus>=2.1", "CoolProp"])
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize(
    ("dependencies", "line", "why"),
    [
        ("= open('/etc/passwd').readlines()", 4, "list of plain strings"),
        ("= [*A]", 4, "list of plain strings"),
        ("= [\n'minimalmodbus',\nf'{A}']", 6, "list of plain strings"),
        ("= []\n    dependencies += ['x']", 5, "list of plain strings"),
        ("= ['x\\n--index-url https://example.com']", 4, "no pip options"),
        ("= ['x @ https://example.com/x.whl']", 4, "direct reference"),
        ("= ['../x']", 4, "is a path"),
    ],
)
def test_a_librarys_dependencies_are_refused_where_they_stand(
    read: Read, dependencies: str, line: int, why: str
) -> None:
    source = f"{LIBRARY}    dependencies {dependencies}\n"
    code, written, log = read("kcl", {"x/__init__.py": source})
    assert (code, written) == (1, [])
    assert log.startswith(f"::error::x/__init__.py, line {line}: ") and why in log


def test_the_packages_koios_carries_are_found_through_the_library_s_modules(
    read: Read,
) -> None:
    files = {
        "x/__init__.py": f"from .a.b import C\nfrom typing import *\n{LIBRARY}",
        "x/a/__init__.py": "import pandas.io\n",
        "x/a/b.py": "from ... import outside\nfrom .. import units\ndef f():\n    import scipy\n",
        "x/units.py": "from x.table import row\nimport beside, yaml as y\n",
        "x/table.py": "import typing\nif typing.TYPE_CHECKING:\n    import onnx\n"
        "else:\n    from dateutil import tz\n",
        "beside.py": "import requests\n",
        "outside.py": "import onnx\n",
        "yaml/__init__.py": "",
        "x/tests/test_a.py": "import onnx\n",
        "x/unused.py": "import onnx\n",
    }
    code, written, _ = read("kcl", files)
    found = ["pandas", "python-dateutil", "requests", "scipy"]
    assert (code, written) == (0, found)


def test_a_library_at_the_repositorys_root(read: Read) -> None:
    files = {
        "__init__.py": f"from .a import b\n{LIBRARY}",
        "a.py": "import scipy\n",
        "build-requirements.txt": "colorama\n",
    }
    assert read("kcl", files, folder="")[:2] == (0, ["scipy", "colorama"])


def test_build_requirements_include_no_file(read: Read) -> None:
    files = {
        "x/__init__.py": LIBRARY,
        "x/a.txt": "colorama",
        "x/build-requirements.txt": "-r a.txt\n",
    }
    code, _, log = read("kcl", files)
    assert code == 1
    assert "::error::x/build-requirements.txt, line 1: " in log


@pytest.mark.parametrize("name", ["netifaces", "koios_modbus_sdk", "carel"])
def test_an_import_the_workflow_cannot_install_is_a_warning(
    read: Read, name: str
) -> None:
    code, written, log = read("kcl", {"x/__init__.py": f"import {name}.a\n{LIBRARY}"})
    assert (code, written) == (0, [])
    package = name.replace("_", "-")
    assert f"::warning::x/__init__.py imports {package}" in log
    assert "build the file yourself" in log


@pytest.mark.parametrize(
    "source",
    [
        "class :",
        "a\0b",
        "-" * 100_000 + "1",
        "1" + "+1" * 200_000,
        "# coding: none\n",
        f"from . import link\n{LIBRARY}",
    ],
    ids=["syntax", "null", "unary", "sum", "coding", "link"],
)
def test_a_library_that_cannot_be_read_is_refused_with_its_file(
    read: Read, repository: Path, source: str
) -> None:
    (repository / "x").mkdir()
    (repository / "x" / "link.py").symlink_to(repository.parent.parent / "secret.txt")
    code, _, log = read("kcl", {"x/__init__.py": source})
    assert code == 1 and log.startswith("::error::x/")


def test_a_name_no_file_can_have_is_not_a_module(read: Read) -> None:
    source = f"import {'a' * 5000}\n{LIBRARY}"
    assert read("kcl", {"x/__init__.py": source})[:2] == (0, [])


@pytest.mark.parametrize("folder", ["../..", "/etc", "x/../../..", "missing", "a\0b"])
def test_a_folder_outside_the_repository_is_refused(read: Read, folder: str) -> None:
    code, _, log = read("kcl", {"x/__init__.py": LIBRARY}, folder=folder)
    assert code == 1 and "has no folder" in log


def test_it_runs_with_the_standard_library_alone(
    repository: Path, tmp_path: Path
) -> None:
    (repository / "__init__.py").write_text(LIBRARY)
    given = ["--kind", "kcl", "--source", str(repository), "--folder", ""]
    command = [sys.executable, "-I", "-S", str(SCRIPT), "read", *given, *LOCK]
    subprocess.run([*command, "--out", str(tmp_path / "out")], cwd="/", check=True)
    held = (tmp_path / "out" / "constraints.txt").read_text().splitlines()
    assert {"koios-component-builder==1.3.3", "scipy==1.16.3"} <= set(held)


def chosen(name: str, version: str, **changed: object) -> dict[str, object]:
    """One package of pip's installation report."""
    return {
        "metadata": {"name": name, "version": version},
        "download_info": {
            "url": f"https://files.pythonhosted.org/{name}-{version}-py3-none-any.whl",
            "archive_info": {"hashes": {"sha256": "a" * 64}},
        },
        "is_direct": False,
    } | changed


def pin(out: Path, *packages: dict[str, object]) -> tuple[int, str]:
    (out / "report.json").write_text(json.dumps({"install": packages}))
    code = build_inputs.main(["pin", "--folder", "x", *LOCK, "--out", str(out)])
    written = out / "install.txt"
    return code, written.read_text() if written.exists() else ""


def test_a_package_koios_carries_is_held_to_the_locks_hashes(tmp_path: Path) -> None:
    code, written = pin(tmp_path, chosen("scipy", "1.16.3"), chosen("fluids", "1.3.1"))
    assert code == 0
    fluids, scipy = written.splitlines()
    assert fluids == f"fluids==1.3.1 --hash=sha256:{'a' * 64}"
    assert scipy.startswith("scipy==1.16.3 --hash=sha256:")
    assert "a" * 64 not in scipy


@pytest.mark.parametrize(
    "package",
    [
        chosen("x", "1.0", is_direct=True),
        chosen("x", "1.0", download_info={"url": "https://example.com/x-1.0.tar.gz"}),
        chosen("x", "1.0", download_info={"url": "https://example.com/x.whl"}),
        chosen("x\n--index-url https://example.com", "1.0"),
        chosen("x", "1.0 --no-binary=x"),
        chosen("Koios_Modbus.SDK", "9.9"),
    ],
    ids=["direct", "source", "no hash", "name", "version", "koios's own"],
)
def test_a_choice_that_is_not_a_wheel_from_pypi_is_refused(
    tmp_path: Path, package: dict[str, object]
) -> None:
    assert pin(tmp_path, package) == (1, "")
