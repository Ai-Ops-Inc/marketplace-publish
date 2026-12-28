"""Install the development tools into ``.venv``, each by its hash.

    python3 scripts/install_tools.py

uv.lock holds uv as well, so pip installs that one by its hash, and uv the rest,
from wheels alone. actionlint has none on PyPI and comes from its own release on
GitHub. In a workflow, the steps after it find the tools on their path. Standard
library only, because nothing is installed when it runs.
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENVIRONMENT = ROOT / ".venv"
ACTIONLINT = "1.7.12"
# Each machine's archive and its SHA-256, from the release's checksums.txt.
ARCHIVES = {
    "x86_64": (
        "linux_amd64",
        "8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8",
    ),
    "aarch64": (
        "linux_arm64",
        "325e971b6ba9bfa504672e29be93c24981eeb1c07576d730e9f7c8805afff0c6",
    ),
}


def requirement(name: str, lock: str) -> str:
    """The package in uv.lock, as a line for pip."""
    (package,) = [p for p in tomllib.loads(lock)["package"] if p["name"] == name]
    hashes = [wheel["hash"] for wheel in package["wheels"]]
    return " ".join(
        [f"{name}=={package['version']}", *(f"--hash={each}" for each in hashes)]
    )


def actionlint(archive: bytes, sha256: str) -> bytes:
    """The program in the release's archive, once the archive is the one its hash names."""
    if (given := hashlib.sha256(archive).hexdigest()) != sha256:
        raise SystemExit(f"actionlint's archive has the SHA-256 {given}, not {sha256}.")
    with tarfile.open(fileobj=io.BytesIO(archive)) as held:
        program = held.extractfile("actionlint")
        assert program is not None
        return program.read()


def install_actionlint(folder: Path) -> None:
    name, sha256 = ARCHIVES[platform.machine()]
    url = (
        f"https://github.com/rhysd/actionlint/releases/download/v{ACTIONLINT}/"
        f"actionlint_{ACTIONLINT}_{name}.tar.gz"
    )
    with urllib.request.urlopen(url, timeout=60) as answer:
        program = actionlint(answer.read(), sha256)
    (folder / "actionlint").write_bytes(program)
    (folder / "actionlint").chmod(0o755)


def main() -> None:
    with tempfile.TemporaryDirectory() as made:
        first = Path(made, "uv")
        venv.create(first, with_pip=True)
        wanted = Path(made, "uv.txt")
        lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
        wanted.write_text(requirement("uv", lock), encoding="utf-8")
        pip = [first / "bin/python", "-m", "pip", "install", "--quiet"]
        subprocess.run(
            [*pip, "--require-hashes", "--only-binary=:all:", "-r", wanted], check=True
        )
        subprocess.run(
            [first / "bin/uv", "sync", "--locked", "--python", sys.executable],
            cwd=ROOT,
            env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(ENVIRONMENT)},
            check=True,
        )
    install_actionlint(ENVIRONMENT / "bin")
    if path := os.environ.get("GITHUB_PATH"):
        with open(path, "a", encoding="utf-8") as file:
            file.write(f"{ENVIRONMENT / 'bin'}\n")


if __name__ == "__main__":
    main()
