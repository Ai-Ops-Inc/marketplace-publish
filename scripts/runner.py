"""What a step reads from its environment and writes to its log, outputs and summary.

Text that came from a repository, a release or the portal is written only
through here, where it can start no workflow command, no new line and no markup.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

MAX_LINE = 1000
_MARKUP = re.compile(r"([!-/:-@\[-`{-~])")


def env(name: str) -> str:
    return os.environ.get(name, "")


def attempt() -> int:
    """Which attempt of the run this is, from 1."""
    return int(env("GITHUB_RUN_ATTEMPT") or 1)


def plain(text: object, limit: int = MAX_LINE) -> str:
    """The text as one line of characters that print, with none of the commands GitHub reads anywhere in a line."""
    printing = "".join(c if c.isprintable() else " " for c in str(text))
    line = " ".join(printing.split()).replace("##[", "## [")
    return line if len(line) <= limit else f"{line[: limit - 1]}…"


def _command(name: str, value: str) -> None:
    escaped = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::{name}::{escaped}", flush=True)


def mask(secret: str) -> None:
    """Have GitHub replace the secret wherever the job would print it."""
    if secret:
        _command("add-mask", secret)


def notice(message: object) -> None:
    _command("notice", plain(message))


def warning(message: object) -> None:
    _command("warning", plain(message))


def error(message: object) -> None:
    _command("error", plain(message))


def log(message: object) -> None:
    """A line of the log alone, which starts with no command."""
    print(f"- {plain(message)}", flush=True)


def output(name: str, value: Any) -> None:
    """An output of the step, as JSON on one line."""
    line = json.dumps(value, separators=(",", ":"))
    with open(env("GITHUB_OUTPUT") or os.devnull, "a", encoding="utf-8") as file:
        file.write(f"{name}={line}\n")


def markdown(text: object) -> str:
    """The text as Markdown that renders as the text."""
    return _MARKUP.sub(r"\\\1", plain(text))


def summary(*lines: str) -> None:
    with open(env("GITHUB_STEP_SUMMARY") or os.devnull, "a", encoding="utf-8") as file:
        file.write("\n".join(lines) + "\n")
