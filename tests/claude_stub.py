"""A stand-in for Anthropic's API, so tests can drive the real ``claude`` program.

It listens on 127.0.0.1 and plays back scripted model replies. The program under
test gets a fake key and an empty configuration folder, so no real credential is
available to it and nothing is billed. Used by automated tests only.
"""

import json
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

FAKE_KEY = "test-key-not-a-real-credential"


@dataclass(frozen=True)
class ToolCall:
    name: str
    input: dict[str, Any]


@dataclass(frozen=True)
class HttpError:
    status: int
    type: str
    message: str


@dataclass(frozen=True)
class Pause:
    """Say nothing for a while, as a slow model would."""

    seconds: float


Turn = str | ToolCall | HttpError | Pause
"""One model reply: some text, a request to use a tool, a failure or a delay."""


@dataclass
class Stub:
    url: str
    turns: list[Turn]
    side_reply: Turn = "ok"
    """The answer to requests that offer no tools."""
    closing: threading.Event = field(default_factory=threading.Event)
    requests: list[dict[str, Any]] = field(default_factory=list)
    """Bodies of the agent's own model requests, in order."""
    credentials: list[str] = field(default_factory=list)
    """Every credential header received, to prove only the fake one is ever sent."""

    def environment(self, config_dir: Path) -> dict[str, str]:
        """Variables that point ``claude`` at this server and away from any real login."""
        config_dir.mkdir(parents=True, exist_ok=True)
        return {
            "ANTHROPIC_BASE_URL": self.url,
            "ANTHROPIC_API_KEY": FAKE_KEY,
            "CLAUDE_CONFIG_DIR": str(config_dir),
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CODE_MAX_RETRIES": "0",
            "DISABLE_AUTOUPDATER": "1",
        }


def _events(model: str, turn: Turn, number: int) -> Iterator[tuple[str, dict[str, Any]]]:
    usage = {"input_tokens": 100, "output_tokens": 1}
    message: dict[str, Any] = {
        "id": f"msg_{number}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": usage,
    }
    yield "message_start", {"message": message}
    if isinstance(turn, ToolCall):
        block = {"type": "tool_use", "id": f"toolu_{number}", "name": turn.name, "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(turn.input)}
        reason = "tool_use"
    else:
        block = {"type": "text", "text": ""}
        delta = {"type": "text_delta", "text": str(turn)}
        reason = "end_turn"
    yield "content_block_start", {"index": 0, "content_block": block}
    yield "content_block_delta", {"index": 0, "delta": delta}
    yield "content_block_stop", {"index": 0}
    stop = {"stop_reason": reason, "stop_sequence": None}
    yield "message_delta", {"delta": stop, "usage": {"output_tokens": 20}}
    yield "message_stop", {}


def _handler(stub: Stub, lock: threading.Lock) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _json(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self._json(404, {})

        do_HEAD = do_GET  # noqa: N815 - name required by the standard library

        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("content-length", 0)))
            with lock:
                stub.credentials += [
                    value
                    for name in ("authorization", "x-api-key")
                    if (value := self.headers.get(name))
                ]
            if not self.path.split("?")[0].endswith("/v1/messages"):
                self._json(404, {})
                return
            body = json.loads(raw)
            with lock:
                # Side requests (titles and the like) offer no tools.
                if body.get("tools"):
                    stub.requests.append(body)
                    turn: Turn = stub.turns.pop(0) if stub.turns else "Finished."
                else:
                    turn = stub.side_reply
                number = len(stub.requests)
            if isinstance(turn, Pause):
                stub.closing.wait(turn.seconds)
                turn = "Sorry for the delay."
            if isinstance(turn, HttpError):
                error = {"type": turn.type, "message": turn.message}
                self._json(turn.status, {"type": "error", "error": error})
                return
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for name, data in _events(body["model"], turn, number):
                chunk = f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n"
                self.wfile.write(chunk.encode())
            self.wfile.flush()

    return Handler


@contextmanager
def api_stub(turns: Sequence[Turn] = ()) -> Iterator[Stub]:
    stub = Stub(url="", turns=list(turns))
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(stub, threading.Lock()))
    stub.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        yield stub
    finally:
        stub.closing.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)
