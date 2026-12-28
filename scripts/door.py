"""The portal's door for a run: signing in, uploading, and saying why nothing was uploaded.

``contract/door.schema.json`` holds what each request sends and gets back, and
``contract/codes.json`` what to do about each refusal. The portal's address and
the audience of the run's token are fixed in ``contract/portals.json``, so no
input can send a token somewhere else.
"""

from __future__ import annotations

import http.client
import json
import random
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import runner

CONTRACT = Path(__file__).resolve().parent.parent / "contract"
CODES: dict[str, dict[str, Any]] = json.loads(
    (CONTRACT / "codes.json").read_text(encoding="utf-8")
)
PORTALS: dict[str, dict[str, Any]] = json.loads(
    (CONTRACT / "portals.json").read_text(encoding="utf-8")
)
BASE = "/api/marketplace/github/"
GRANT_HEADER = "X-Marketplace-Grant"
USER_AGENT = "ai-ops-marketplace-publish"

# What a pull request, which publishes nothing, passes in spite of.
OUTAGES = {"PORTAL_UNREACHABLE", "GITHUB_UNREACHABLE", "UNAVAILABLE"}

MAX_REQUEST_BYTES = 256 * 1024
MAX_ANSWER_BYTES = 16 * 1024 * 1024
FIRST_WAIT, LONGEST_WAIT = 2.0, 60.0
ANSWER_SECONDS, STORE_SECONDS = 60, 300
# What a request may take once the job's time is up, to say what became of the rest.
LAST_SECONDS = 10
# A request the portal keeps failing on is one it cannot read.
SERVER_ERRORS = 3
STORE_TRIES = 6


class Refused(Exception):
    """Why something was not done, with a code of ``contract/codes.json`` or a newer one of the portal's; blank when the workflow's own input is wrong."""

    def __init__(
        self,
        code: str,
        detail: str,
        *,
        retry_after: float = 0,
        stops_run: bool | None = None,
    ) -> None:
        super().__init__(detail)
        rule = CODES.get(code, {})
        self.code = code
        self.retry_after = retry_after
        self.signs_in = rule.get("retry") == "sign_in"
        self.reported = bool(rule.get("reported"))
        self.stops_run = bool(rule.get("stops_run")) if stops_run is None else stops_run


class NoAnswer(Refused):
    """No answer, or not one of the service's own, as while it is deployed."""

    # The HTTP status, when there was one.
    status: int = 0


class Budget:
    """The seconds the job can still spend waiting, between requests and for an answer to one."""

    def __init__(self, seconds: float) -> None:
        self._ends = time.monotonic() + seconds

    def left(self) -> float:
        return max(0.0, self._ends - time.monotonic())

    def timeout(self, seconds: float) -> float:
        """How long a request may go without an answer: no longer than the job has left."""
        return min(seconds, max(self.left(), LAST_SECONDS))

    def wait(self, seconds: float, why: object) -> bool:
        """Wait, or say at once that there is no time for it."""
        if time.monotonic() + seconds > self._ends:
            return False
        runner.log(f"{why} Trying again in {seconds:.0f} seconds.")
        time.sleep(seconds)
        return True


def repeated[T](
    budget: Budget, attempt: Callable[[], T], tries: int | None = None
) -> T:
    """What the attempt gives, repeated when the refusal says to, and with growing waits when there was no answer."""
    growing, silent = FIRST_WAIT, 0
    while True:
        try:
            return attempt()
        except NoAnswer as failure:
            silent += 1
            if silent == tries:
                raise
            # Spread, so the runs an outage held do not all come back at once.
            wait = max(growing * random.uniform(0.75, 1.25), failure.retry_after)
            growing = min(growing * 2, LONGEST_WAIT)
            if not budget.wait(wait, failure):
                raise
        except Refused as refusal:
            if not refusal.retry_after or not budget.wait(refusal.retry_after, refusal):
                raise


class _Unredirected(urllib.request.HTTPRedirectHandler):
    """A redirect is an answer: following one would send its headers, secrets included, to another host."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_Unredirected)


@contextmanager
def opened(
    request: urllib.request.Request, silent: str, who: str, timeout: float
) -> Iterator[Any]:
    """The answer to one request, whatever its status. ``NoAnswer`` with the code ``silent`` when there is none."""
    request.add_header("User-Agent", USER_AGENT)
    try:
        try:
            response = _OPENER.open(request, timeout=timeout)
        except urllib.error.HTTPError as answered:
            response = answered
        with response:
            yield response
    except (OSError, http.client.HTTPException) as failure:
        # Named by its type: the text can hold an address that is a secret.
        reason = getattr(failure, "reason", failure)
        name = type(reason if isinstance(reason, Exception) else failure).__name__
        raise NoAnswer(silent, f"{who} did not answer ({name}).") from None


def read_json(response: Any) -> Any:
    """The answer's JSON, or None when it is something else."""
    try:
        return json.loads(response.read(MAX_ANSWER_BYTES))
    except (ValueError, RecursionError):
        return None


def asked_to_wait(response: Any) -> float:
    asked = response.headers.get("Retry-After") or ""
    return float(asked) if asked.isascii() and asked.isdigit() else 0


def encoded(body: Any) -> bytes:
    # "replace" for a file name that is not UTF-8.
    return json.dumps(body, ensure_ascii=False).encode("utf-8", "replace")


class Portal:
    def __init__(self, name: str, organization: str, budget: Budget) -> None:
        if name not in PORTALS:
            raise Refused(
                "",
                f"The portal input is {name or 'blank'}. It takes {' or '.join(PORTALS)}.",
            )
        self.url: str = PORTALS[name]["url"]
        self.audience: str = PORTALS[name]["audience"]
        self.organization = organization
        self.budget = budget
        self.links: dict[str, dict[str, Any]] = {}
        # Why the run has nothing to do, when it has no links.
        self.skipped = ""

    def sign_in(self) -> None:
        """Get the listings linked to this run, each with a new grant. A refusal stops the run whatever its code."""
        try:
            signed_in = repeated(self.budget, self._sign_in)
        except Refused as refusal:
            refusal.stops_run = True
            raise
        for link in signed_in["links"]:
            runner.mask(link["grant"])
        self.links = {link["link"]: link for link in signed_in["links"]}
        self.skipped = signed_in["skipped"]

    def _sign_in(self) -> dict[str, Any]:
        return self.ask(
            "POST", "token", {"token": self._token(), "organization": self.organization}
        )

    def _token(self) -> str:
        """A new token from GitHub, which lasts about five minutes, for this portal alone."""
        url = runner.env("ACTIONS_ID_TOKEN_REQUEST_URL")
        bearer = runner.env("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
        if not url or not bearer:
            raise Refused(
                "NO_ID_TOKEN",
                "GitHub gave the run no token to sign in with. Give the job that calls this "
                "workflow permissions: contents: read and id-token: write.",
            )
        runner.mask(bearer)
        request = urllib.request.Request(
            f"{url}{'&' if '?' in url else '?'}audience={quote(self.audience, safe='')}",
            headers={"Authorization": f"bearer {bearer}"},
        )
        with opened(
            request,
            "GITHUB_UNREACHABLE",
            "GitHub",
            self.budget.timeout(ANSWER_SECONDS),
        ) as response:
            given = read_json(response)
            token = given.get("value") if isinstance(given, dict) else None
            if response.status != 200 or not isinstance(token, str) or not token:
                raise NoAnswer(
                    "GITHUB_UNREACHABLE",
                    f"GitHub gave the run no token to sign in with ({response.status}).",
                    retry_after=asked_to_wait(response),
                )
        runner.mask(token)
        return token

    def ask(
        self, method: str, path: str, body: Any = None, grant: str = ""
    ) -> dict[str, Any]:
        request = urllib.request.Request(
            f"{self.url}{BASE}{path}",
            data=None if method == "GET" else encoded(body or {}),
            method=method,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        )
        if grant:
            request.add_header(GRANT_HEADER, grant)
        with opened(
            request,
            "PORTAL_UNREACHABLE",
            "The portal",
            self.budget.timeout(ANSWER_SECONDS),
        ) as response:
            answer, status = read_json(response), response.status
            if isinstance(answer, dict) and status in (200, 201):
                return answer
            if status >= 400 and isinstance(answer, dict):
                code, detail = answer.get("code"), answer.get("detail")
                if isinstance(code, str) and isinstance(detail, str):
                    raise Refused(
                        code, detail, retry_after=answer.get("retry_after") or 0
                    )
            failure = NoAnswer(
                "PORTAL_UNREACHABLE",
                f"The portal did not answer as it should ({status}).",
                retry_after=asked_to_wait(response),
            )
            failure.status = status
            raise failure

    def link(self, link: str) -> dict[str, Any]:
        """The link as the last sign-in gave it."""
        if link not in self.links:
            raise Refused("NOT_LINKED", "The repository was unlinked from the listing.")
        return self.links[link]

    def _call(
        self, link: str, method: str, path: str, body: Any = None
    ) -> dict[str, Any]:
        """A request with the link's grant, and with a new one when the portal asks for that."""
        errors = asked = 0

        def attempt() -> dict[str, Any]:
            nonlocal errors, asked
            asked += 1
            try:
                return self.ask(method, path, body, self.link(link)["grant"])
            except NoAnswer as failure:
                errors += failure.status == 500
                if errors < SERVER_ERRORS:
                    raise
            raise Refused(
                "BAD_REQUEST", f"The portal failed on the request {errors} times (500)."
            )

        renewed = False
        while True:
            asked = 0
            try:
                return repeated(self.budget, attempt)
            except Refused as refusal:
                # A new grant refused at once would be refused again. One that waited its
                # turn in a full queue may have expired.
                if not refusal.signs_in or (renewed and asked == 1):
                    raise
            self.sign_in()
            renewed = True

    def start(self, link: str, upload: dict[str, Any]) -> dict[str, Any]:
        """Where to store the listing's file, or why it is skipped."""
        started = self._call(link, "POST", "uploads", upload)
        if "url" in started:
            runner.mask(started["url"])
        return started

    def store(self, link: str, started: dict[str, Any], path: Path) -> None:
        """PUT the file, again when there was no answer.

        The address takes the file once and for a limited time, so it may refuse a
        repeat of a PUT that stored the file. The portal's read then says what arrived.
        """
        headers = {
            **started["headers"],
            "Content-Type": "application/octet-stream",
            "Content-Length": str(path.stat().st_size),
        }
        if started["send_grant"]:
            headers[GRANT_HEADER] = self.link(link)["grant"]

        repeats = False

        def attempt() -> None:
            nonlocal repeats
            repeat, repeats = repeats, True
            with path.open("rb") as file:
                request = urllib.request.Request(
                    started["url"], data=file, method="PUT", headers=headers
                )
                with opened(
                    request,
                    "NOT_STORED",
                    "The portal's storage",
                    self.budget.timeout(STORE_SECONDS),
                ) as response:
                    if response.status < 300 or (
                        repeat and response.status in (403, 409)
                    ):
                        return
                    said = f"The portal's storage did not take the file ({response.status})."
                    if response.status >= 500 or response.status in (408, 429):
                        raise NoAnswer(
                            "NOT_STORED", said, retry_after=asked_to_wait(response)
                        )
                    raise Refused("NOT_STORED", said)

        repeated(self.budget, attempt, STORE_TRIES)

    def finish(self, link: str, upload: str) -> dict[str, Any]:
        return self._call(link, "POST", f"uploads/{quote(upload, safe='')}/finish")

    def state(self, link: str, upload: str) -> dict[str, Any]:
        return self._call(link, "GET", f"uploads/{quote(upload, safe='')}")

    def report(self, link: str, code: str) -> None:
        """Have the listing's Settings say why the run uploaded nothing for it."""
        self._call(link, "POST", "failures", {"code": code})
