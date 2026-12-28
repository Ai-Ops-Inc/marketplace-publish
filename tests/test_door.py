"""How a run speaks to the portal, on the answers it recorded: ``contract/fixtures/door/``."""

from __future__ import annotations

from pathlib import Path

import door
import pytest
from conftest import Clock
from door import Budget, Portal, Refused
from stubs import Answer, GitHub, recorded
from stubs import Portal as Recorded

pytestmark = pytest.mark.usefixtures("environ")

REQUEST = {"filename": "a.kcl", "size_bytes": 4}
STARTS, STATE = "POST uploads", "GET uploads/{upload}"


@pytest.fixture
def client(clock: Clock, portal: Recorded) -> Portal:
    return Portal("production", "northfield", Budget(600))


@pytest.fixture
def signed_in(client: Portal, portal: Recorded) -> Portal:
    portal.says("release")
    client.sign_in()
    return client


@pytest.fixture
def link(signed_in: Portal) -> str:
    return next(iter(signed_in.links))


def test_each_attempt_to_sign_in_brings_a_new_token(
    client: Portal, portal: Recorded, github: GitHub, clock: Clock
) -> None:
    busy = {"code": "GITHUB_UNREACHABLE", "detail": "Later.", "retry_after": 30}
    portal.gives("POST token", Answer(503, busy), Answer(502, b"<html>"))
    portal.says("release")
    client.sign_in()

    assert [asked.sent for asked in portal.sent("POST token")] == [
        {"token": f"run-token-{n}", "organization": "northfield"} for n in range(3)
    ]
    assert {asked.path for asked in github.asked_for("/token")} == {
        "/token?api-version=2.0&audience=portal.example"
    }
    assert clock.waits[0] == 30


def test_waits_grow_and_end_with_the_job_s_time(
    client: Portal, portal: Recorded, clock: Clock
) -> None:
    portal.gives("POST token", Answer(body=None))
    with pytest.raises(Refused) as refused:
        client.sign_in()

    assert (refused.value.code, refused.value.stops_run) == ("PORTAL_UNREACHABLE", True)
    assert 1.5 <= clock.waits[0] <= 2.5
    assert 45 <= clock.waits[-1] <= 75
    assert 500 < clock.now <= 600


def test_a_refused_sign_in_is_not_asked_again_and_stops_the_run(
    client: Portal, portal: Recorded
) -> None:
    portal.says("not-linked")
    with pytest.raises(
        Refused, match="No listing of northfield is published"
    ) as refused:
        client.sign_in()
    assert (refused.value.code, refused.value.stops_run) == ("NOT_LINKED", True)
    assert len(portal.sent("POST token")) == 1


def test_a_run_without_a_token_says_what_the_caller_grants(
    client: Portal, environ: pytest.MonkeyPatch
) -> None:
    environ.delenv("ACTIONS_ID_TOKEN_REQUEST_URL")
    with pytest.raises(Refused, match="id-token: write") as refused:
        client.sign_in()
    assert refused.value.code == "NO_ID_TOKEN"


def test_an_expired_grant_is_replaced_once(
    signed_in: Portal, portal: Recorded, link: str
) -> None:
    portal.answers["POST token"].clear()
    portal.says("release")["links"][0]["grant"] = "newer-grant"
    portal.says("grant-expired", "upload-started")
    assert "url" in signed_in.start(link, REQUEST)
    grants = [asked.headers["x-marketplace-grant"] for asked in portal.sent(STARTS)]
    assert grants == ["grant-1", "newer-grant"]

    portal.answers[STARTS].clear()
    portal.says("grant-expired")
    with pytest.raises(Refused) as refused:
        signed_in.start(link, REQUEST)
    assert refused.value.code == "GRANT_EXPIRED"
    assert len(portal.sent(STARTS)) == 4


def test_a_full_queue_is_waited_for_past_the_grant_s_life(
    signed_in: Portal, portal: Recorded, link: str, clock: Clock
) -> None:
    portal.says("queue-full", "grant-expired", "queue-full", "grant-expired")
    portal.says("upload-started")
    signed_in.start(link, REQUEST)
    asked = recorded("queue-full")["answer"]["retry_after"]
    assert clock.waits == [asked, asked]


def test_a_request_the_portal_keeps_failing_on_stops_the_listing(
    signed_in: Portal, portal: Recorded, link: str
) -> None:
    portal.gives(STARTS, Answer(500, b"oops"))
    with pytest.raises(Refused) as refused:
        signed_in.start(link, REQUEST)
    assert (refused.value.code, refused.value.stops_run) == ("BAD_REQUEST", False)
    assert refused.value.reported
    assert len(portal.sent(STARTS)) == 3


def test_a_code_this_release_does_not_know_stops_the_listing(
    signed_in: Portal, portal: Recorded, link: str
) -> None:
    portal.gives(STARTS, Answer(400, {"code": "NEWER", "detail": "A newer reason."}))
    with pytest.raises(Refused, match="A newer reason") as refused:
        signed_in.start(link, REQUEST)
    assert (refused.value.code, refused.value.stops_run) == ("NEWER", False)


def test_no_secret_follows_a_redirect(
    signed_in: Portal, portal: Recorded, link: str, github: GitHub, tmp_path: Path
) -> None:
    before = len(github.asked)
    away = Answer(307, headers={"Location": f"{github.url}/elsewhere"})
    signed_in.budget = Budget(0)
    portal.gives(STATE, away)
    portal.storage = [away]
    (tmp_path / "a.kcl").write_bytes(b"file")
    started = portal.says("upload-started")
    with pytest.raises(Refused, match="307"):
        signed_in.state(link, "x")
    with pytest.raises(Refused, match="307"):
        signed_in.store(link, started, tmp_path / "a.kcl")
    assert len(github.asked) == before


OVERWRITTEN = {"x-ms-error-code": "UnauthorizedBlobOverwrite"}


@pytest.mark.parametrize(
    ("answers", "puts", "code"),
    [
        ([Answer(503), Answer(body=None), Answer(201)], 3, None),
        ([Answer(200)], 1, None),
        # The address takes a file once: an answer was lost, and the file was stored.
        ([Answer(body=None), Answer(409)], 2, None),
        ([Answer(body=None), Answer(403, headers=OVERWRITTEN)], 2, None),
        ([Answer(403)], 1, "NOT_STORED"),
        ([Answer(500)], door.STORE_TRIES, "NOT_STORED"),
    ],
)
def test_the_file_is_sent_whole_until_it_is_stored(
    signed_in: Portal,
    portal: Recorded,
    link: str,
    tmp_path: Path,
    answers: list[Answer],
    puts: int,
    code: str | None,
) -> None:
    portal.storage = answers
    (tmp_path / "a.kcl").write_bytes(b"whole file")
    started = portal.says("upload-started")
    # What blob storage needs, which gets no grant.
    started |= {"headers": {"x-ms-blob-type": "BlockBlob"}, "send_grant": False}
    if code:
        with pytest.raises(Refused) as refused:
            signed_in.store(link, started, tmp_path / "a.kcl")
        assert (refused.value.code, refused.value.reported) == (code, True)
    else:
        signed_in.store(link, started, tmp_path / "a.kcl")
    assert portal.stored == [b"whole file"] * puts
    headers = portal.asked[-1].headers
    assert headers["x-ms-blob-type"] == "BlockBlob"
    assert "x-marketplace-grant" not in headers


def test_a_portal_that_is_not_one_is_refused() -> None:
    with pytest.raises(Refused, match="It takes production or dev") as refused:
        Portal("https://evil.test", "northfield", Budget(0))
    # The portal was asked nothing, so none of its codes says what to do.
    assert refused.value.code == ""
