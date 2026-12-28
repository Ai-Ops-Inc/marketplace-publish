"""What a run of the workflow talks to, on localhost: GitHub, and the portal as it was recorded."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

CONTRACT = Path(__file__).resolve().parent.parent / "contract"
DOOR = "/api/marketplace/github/"
RUN_TOKEN = "ghs_run"
REQUEST_TOKEN = "request-token"


@dataclass
class Asked:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes

    @property
    def sent(self) -> Any:
        return json.loads(self.body or b"null")


@dataclass
class Answer:
    status: int = 200
    # JSON unless it is bytes. None hangs up without a word.
    body: Any = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)


class Server:
    """``answer`` says what each request gets, and ``asked`` keeps what each one was."""

    def __init__(self) -> None:
        self.asked: list[Asked] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def handle_one(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                headers = {name.lower(): value for name, value in self.headers.items()}
                asked = Asked(self.command, self.path, headers, self.rfile.read(size))
                stub.asked.append(asked)
                answer = stub.answer(asked)
                if answer.body is None:
                    self.close_connection = True
                    return
                body = answer.body
                if not isinstance(body, bytes):
                    body = json.dumps(body).encode()
                self.send_response(answer.status)
                for name, value in answer.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_PUT = handle_one

            def log_message(self, *args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(
            target=self._server.serve_forever, args=(0.01,), daemon=True
        ).start()

    def answer(self, asked: Asked) -> Answer:
        raise NotImplementedError

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class GitHub(Server):
    """GitHub as a run reads it: its token, its compare API, a release's files and the languages."""

    def __init__(self) -> None:
        super().__init__()
        # What the run's token is worth, by how many were asked for before it.
        self.token = lambda count: f"run-token-{count}"
        # Commits each branch has after the run's; None when the commit is not on it.
        self.branches: dict[str, int | None] = {"main": 0}
        # The release as it is now; None when it is gone.
        self.release: dict[str, Any] | None = None
        self.files: dict[int, bytes] = {}
        self.assets: list[dict[str, Any]] = []
        self.languages: dict[str, int] = {"Python": 2048}
        # A path to its next answers, given before any of the above.
        self.next: dict[str, list[Answer]] = {}
        # Another address of this server, where a redirect must not take the run's token.
        self.storage = self.url.replace("127.0.0.1", "localhost")

    def attach(self, name: str, content: bytes, **changed: Any) -> None:
        number = 40 + len(self.assets)
        self.files[number] = content
        self.assets.append(
            {
                "id": number,
                "name": name,
                "size": len(content),
                "state": "uploaded",
                "digest": f"sha256:{hashlib.sha256(content).hexdigest()}",
            }
            | changed
        )

    def asked_for(self, part: str) -> list[Asked]:
        return [asked for asked in self.asked if part in asked.path]

    def answer(self, asked: Asked) -> Answer:
        path = asked.path.split("?")[0]
        for part, answers in self.next.items():
            if part in path and answers:
                return answers.pop(0)
        if path == "/token":
            if asked.headers.get("authorization") != f"bearer {REQUEST_TOKEN}":
                return Answer(401)
            return Answer(
                body={"value": self.token(len(self.asked_for("/token?")) - 1)}
            )
        if path.startswith("/storage/"):
            if "authorization" in asked.headers:
                return Answer(400)
            return Answer(body=self.files[int(path.rsplit("/", 1)[1])])
        if asked.headers.get("authorization") != f"Bearer {RUN_TOKEN}":
            return Answer(401)
        if compared := re.search(r"/compare/refs%2Fheads%2F([^/]+)\.\.\.", path):
            branch = unquote(compared[1])
            if branch not in self.branches:
                return Answer(404)
            after = self.branches[branch]
            if after is None:
                return Answer(body={"status": "diverged", "behind_by": 3})
            status = "behind" if after else "identical"
            return Answer(body={"status": status, "behind_by": after})
        if path.endswith("/languages"):
            return Answer(body=self.languages)
        if path.endswith("/assets"):
            page = int(re.search(r"[?&]page=(\d+)", asked.path)[1])
            return Answer(body=self.assets[(page - 1) * 100 : page * 100])
        if path.endswith("/releases/7"):
            return Answer(body=self.release) if self.release else Answer(404)
        if "/releases/assets/" in path:
            number = path.rsplit("/", 1)[1]
            if int(number) not in self.files:
                return Answer(404)
            return Answer(302, headers={"Location": f"{self.storage}/storage/{number}"})
        return Answer(404)


def recorded(name: str) -> dict[str, Any]:
    """An answer the portal gave: its ``request``, ``status`` and ``answer``."""
    path = CONTRACT / "fixtures" / "door" / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8"))


class Portal(Server):
    """The portal's door, which gives each call its answers in turn, and the last one from then on."""

    def __init__(self) -> None:
        super().__init__()
        self.answers: dict[str, list[Answer]] = {}
        self.stored: list[bytes] = []
        self.storage = [Answer(201)]

    def says(self, *names: str, call: str = "") -> dict[str, Any]:
        """Queue recorded answers to their own calls, or to ``call``; the last one's body, for a test to change."""
        for name in names:
            found = recorded(name)
            text = json.dumps(found["answer"]).replace("{portal}", self.url)
            answer = Answer(found["status"], json.loads(text))
            self.gives(call or found["request"], answer)
        return answer.body

    def gives(self, call: str, *answers: Answer) -> None:
        self.answers.setdefault(call, []).extend(answers)

    @staticmethod
    def call(asked: Asked) -> str:
        path = re.sub(
            r"^uploads/[^/]+", "uploads/{upload}", asked.path.removeprefix(DOOR)
        )
        return f"{asked.method} {path}"

    def sent(self, call: str) -> list[Asked]:
        return [asked for asked in self.asked if self.call(asked) == call]

    def answer(self, asked: Asked) -> Answer:
        if asked.method == "PUT":
            self.stored.append(asked.body)
            return self.storage.pop(0) if len(self.storage) > 1 else self.storage[0]
        queue = self.answers[self.call(asked)]
        return queue.pop(0) if len(queue) > 1 else queue[0]


def run_env(
    github: GitHub,
    folder: Path,
    *,
    event: str = "release",
    notes: str = "What changed.",
    prerelease: bool = False,
    seconds: float = 420,
) -> dict[str, str]:
    """The environment of a step of a run. ``folder`` gets its files."""
    payload: dict[str, Any] = {}
    if event == "release":
        github.release = {"id": 7, "body": notes, "prerelease": prerelease}
        payload["release"] = github.release
    (folder / "event.json").write_text(json.dumps(payload), encoding="utf-8")
    return {
        "ACTIONS_ID_TOKEN_REQUEST_URL": f"{github.url}/token?api-version=2.0",
        "ACTIONS_ID_TOKEN_REQUEST_TOKEN": REQUEST_TOKEN,
        "GITHUB_API_URL": github.url,
        "GITHUB_EVENT_NAME": event,
        "GITHUB_EVENT_PATH": str(folder / "event.json"),
        "GITHUB_OUTPUT": str(folder / "output"),
        "GITHUB_REPOSITORY": "northfield/plant-tools",
        "GITHUB_RUN_ATTEMPT": "2",
        "GITHUB_SHA": "4f1c" * 10,
        "GITHUB_STEP_SUMMARY": str(folder / "summary.md"),
        "GITHUB_TOKEN": RUN_TOKEN,
        "MARKETPLACE_BUDGET_SECONDS": str(seconds),
        "MARKETPLACE_ORGANIZATION": "northfield",
        "MARKETPLACE_PORTAL": "production",
        "MARKETPLACE_WORKFLOW_SHA": "ab12" * 10,
        "RUNNER_TEMP": str(folder),
    }


def outputs(folder: Path) -> dict[str, Any]:
    """The step's outputs, each JSON on one line."""
    path = folder / "output"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return {
        name: json.loads(value)
        for name, _, value in (line.partition("=") for line in lines)
    }
