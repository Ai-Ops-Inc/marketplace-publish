"""A run of the workflow, on localhost and with a clock that only waiting moves."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import door
import pytest
import stubs


class Clock:
    """Stands for ``time`` in the scripts. ``waits`` are the seconds of each wait."""

    def __init__(self) -> None:
        self.now = 0.0
        self.waits: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    found = Clock()
    monkeypatch.setattr(door, "time", found)
    return found


@pytest.fixture
def github() -> Iterator[stubs.GitHub]:
    server = stubs.GitHub()
    yield server
    server.close()


@pytest.fixture
def portal(monkeypatch: pytest.MonkeyPatch) -> Iterator[stubs.Portal]:
    server = stubs.Portal()
    address = {"url": server.url, "audience": "portal.example"}
    monkeypatch.setitem(door.PORTALS, "production", address)
    yield server
    server.close()


@pytest.fixture
def environ(
    monkeypatch: pytest.MonkeyPatch, github: stubs.GitHub, tmp_path: Path
) -> pytest.MonkeyPatch:
    """A release's run, for a test to change."""
    for name, value in stubs.run_env(github, tmp_path).items():
        monkeypatch.setenv(name, value)
    return monkeypatch
