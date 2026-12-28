"""What a run reads of its own event and repository from GitHub, with the job's read token."""

from __future__ import annotations

import hashlib
import json
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cached_property
from itertools import count
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import runner
from door import (
    ANSWER_SECONDS,
    Budget,
    NoAnswer,
    Refused,
    asked_to_wait,
    opened,
    read_json,
    repeated,
)

TRIES = 5
CHUNK_BYTES = 1024 * 1024
REDIRECTS = (301, 302, 303, 307, 308)


class GitHub:
    def __init__(self, budget: Budget, pull_request: bool) -> None:
        self.budget = budget
        self.pull_request = pull_request
        self.sha = runner.env("GITHUB_SHA")
        # The release as it was published; empty on any other event.
        self._published: dict[str, Any] = {}
        if runner.env("GITHUB_EVENT_NAME") == "release":
            payload = Path(runner.env("GITHUB_EVENT_PATH")).read_text(encoding="utf-8")
            self._published = json.loads(payload)["release"]
        api = runner.env("GITHUB_API_URL") or "https://api.github.com"
        self._repository = f"{api}/repos/{runner.env('GITHUB_REPOSITORY')}"

    @contextmanager
    def _opened(self, url: str, accept: str) -> Iterator[Any]:
        """An answer of GitHub's, its redirects followed, the token sent to its API alone."""
        for _ in range(5):
            headers = {"Accept": accept}
            if urlsplit(url).netloc == urlsplit(self._repository).netloc:
                headers["Authorization"] = f"Bearer {runner.env('GITHUB_TOKEN')}"
            request = urllib.request.Request(url, headers=headers)
            with opened(
                request,
                "GITHUB_UNREACHABLE",
                "GitHub",
                self.budget.timeout(ANSWER_SECONDS),
            ) as response:
                location = response.headers.get("Location")
                if response.status not in REDIRECTS or not location:
                    yield response
                    return
                url = urljoin(url, location)
        raise Refused("GITHUB_UNREACHABLE", "GitHub kept redirecting the run.")

    def get(self, path: str = "") -> Any:
        """GitHub's JSON on the repository, or None for what it does not have."""

        def attempt() -> Any:
            url = f"{self._repository}/{path}".removesuffix("/")
            with self._opened(url, "application/vnd.github+json") as response:
                if response.status == 404:
                    return None
                found = read_json(response) if response.status == 200 else None
                if found is None:
                    raise NoAnswer(
                        "GITHUB_UNREACHABLE",
                        f"GitHub did not answer as it should ({response.status}).",
                        retry_after=asked_to_wait(response),
                    )
                return found

        return repeated(self.budget, attempt, TRIES)

    def every(self, path: str) -> list[dict[str, Any]]:
        """The whole of a list GitHub gives in pages; empty for one it does not have."""
        found: list[dict[str, Any]] = []
        for page in count(1):
            listed = self.get(f"{path}?per_page=100&page={page}") or []
            found += listed
            if len(listed) < 100:
                break
        return found

    def commits_after(self, branch: str, sha: str = "") -> int | None:
        """How many commits the branch has after the run's, or after ``sha``; -1 when it is not on the branch, and None when GitHub does not say."""
        # In full, or a tag of the branch's name would be compared instead.
        base = quote(f"refs/heads/{branch}", safe="")
        try:
            found = self.get(f"compare/{base}...{sha or self.sha}?per_page=1")
        except Refused as failure:
            runner.log(failure)
            return None
        if found is None or found["status"] not in ("behind", "identical"):
            return -1
        return found["behind_by"]

    @cached_property
    def release(self) -> dict[str, Any]:
        """The release that started the run, as it is now; empty on any other event.

        GitHub gives a run made again the event of the first one, without what the
        publisher has corrected on the release since.
        """
        if not self._published:
            return {}
        try:
            found = self.get(f"releases/{self._published['id']}")
        except Refused as failure:
            runner.log(failure)
            found = None
        return found or self._published

    def assets(self) -> list[dict[str, Any]]:
        """The files the release carries now. GitHub is still receiving one whose ``state`` is not ``uploaded``."""
        if not self._published:
            return []
        try:
            return self.every(f"releases/{self._published['id']}/assets")
        except Refused as failure:
            raise Refused("RELEASE_FILE_UNREADABLE", str(failure)) from None

    def download(self, asset: dict[str, Any], path: Path) -> None:
        """The release's file, as GitHub has it, at ``path``."""

        def attempt() -> None:
            digest = hashlib.sha256()
            with (
                self._opened(
                    f"{self._repository}/releases/assets/{asset['id']}",
                    "application/octet-stream",
                ) as response,
                path.open("wb") as file,
            ):
                if response.status == 404:
                    raise Refused(
                        "RELEASE_FILE_UNREADABLE",
                        f"The release no longer carries {asset['name']}. Run all jobs again.",
                    )
                while response.status == 200 and (chunk := response.read(CHUNK_BYTES)):
                    digest.update(chunk)
                    file.write(chunk)
            given = (path.stat().st_size, f"sha256:{digest.hexdigest()}")
            # GitHub gives no digest for a file attached before 2025.
            if given != (asset["size"], asset.get("digest") or given[1]):
                raise NoAnswer(
                    "RELEASE_FILE_UNREADABLE",
                    f"GitHub did not give {asset['name']} whole ({response.status}).",
                )

        try:
            repeated(self.budget, attempt, TRIES)
        except NoAnswer as failure:
            raise Refused("RELEASE_FILE_UNREADABLE", str(failure)) from None

    def languages(self) -> dict[str, int]:
        """GitHub's count of the repository's languages; empty when it does not say."""
        try:
            found = self.get("languages")
        except Refused as failure:
            runner.log(failure)
            return {}
        return found or {}
