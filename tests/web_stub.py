"""A local web server that plays back scripted provider replies. Tests only."""

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass(frozen=True)
class Reply:
    body: Any = field(default_factory=dict)
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    delay: float = 0
    raw: bytes | None = None


@dataclass(frozen=True)
class Received:
    method: str
    path: str
    headers: dict[str, str]
    body: Any


Responder = Callable[[Received], Reply]


@dataclass
class WebStub:
    url: str
    replies: list[Reply] = field(default_factory=list)
    """Played back in order, after ``routes`` has had its chance."""
    routes: dict[str, Reply] = field(default_factory=dict)
    """Fixed answers by path."""
    received: list[Received] = field(default_factory=list)
    closing: threading.Event = field(default_factory=threading.Event)

    def bodies(self, path: str) -> list[Any]:
        return [r.body for r in self.received if r.path == path]


def _handler(stub: WebStub, lock: threading.Lock) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _serve(self) -> None:
            raw = self.rfile.read(int(self.headers.get("content-length", 0)))
            request = Received(
                self.command,
                self.path,
                {key.lower(): value for key, value in self.headers.items()},
                json.loads(raw) if raw else None,
            )
            with lock:
                stub.received.append(request)
                reply = stub.routes.get(self.path)
                if reply is None:
                    reply = (
                        stub.replies.pop(0)
                        if stub.replies
                        else Reply({"error": "the stub has nothing left to say"}, status=400)
                    )
            if reply.delay:
                stub.closing.wait(reply.delay)
            data = reply.raw if reply.raw is not None else json.dumps(reply.body).encode()
            try:
                self.send_response(reply.status)
                for name, value in reply.headers.items():
                    self.send_header(name, value)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionError):
                pass

        do_GET = _serve  # noqa: N815 - names required by the standard library
        do_POST = _serve  # noqa: N815

    return Handler


@contextmanager
def web_stub() -> Iterator[WebStub]:
    stub = WebStub(url="")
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


class MemoryVault:
    """Stands in for Windows Credential Manager."""

    def __init__(self) -> None:
        self.saved: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.saved.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.saved[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        from keyring.errors import PasswordDeleteError

        if (service, username) not in self.saved:
            raise PasswordDeleteError("not found")
        del self.saved[(service, username)]
