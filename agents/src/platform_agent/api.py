"""The local API that the pages read (ADR 0007). It only answers questions, and changes nothing.

Any page that is open in the browser can send a request to this machine. So being local is not a
protection, and `OnlyThisSite` refuses what does not come from our own address.
"""

import socket
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, suppress
from typing import Annotated, Any, TypeVar

import uvicorn
from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import AgentError, ServiceError
from .graph import describe
from .log import say, warn
from .runs import STATES, Run, Runs, State, Step

HOST = "127.0.0.1"
PORT = 4100
MAX_RUNS = 500

HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}


Answer = TypeVar("Answer", bound=BaseModel)


class GraphStep(BaseModel):
    name: str
    # model, code or person: who does the work.
    kind: str


class GraphEdge(BaseModel):
    # Empty for the start of the run.
    source: str | None
    # Empty for its end.
    target: str | None
    label: str


class Graph(BaseModel):
    steps: list[GraphStep]
    edges: list[GraphEdge]


class RunList(BaseModel):
    runs: list[Run]
    # Of all the runs, also the ones that are not in the list.
    counts: dict[State, int]


class RunDetails(BaseModel):
    run: Run
    # In order. A step appears again each time that the run comes back to it.
    steps: list[Step]


def create_app(
    open_runs: Callable[[], AbstractContextManager[Runs]], clean: Callable[[str], str], port: int = PORT
) -> FastAPI:
    """`clean` takes the keys and tokens out of a text."""
    # The page with the documentation would load its scripts from another site.
    app = FastAPI(title="platform.ai", docs_url=None, redoc_url=None, openapi_url="/api/openapi.json")
    app.add_middleware(OnlyThisSite, port=port)
    graph = Graph.model_validate(describe())

    @app.exception_handler(ServiceError)
    def explain(request: Request, error: ServiceError) -> JSONResponse:
        # Its text can have internal details, so it goes only to the terminal.
        warn(str(error))
        return JSONResponse({"detail": "a service did not answer. The terminal says why"}, 503)

    @app.get("/api/graph")
    def read_graph() -> Graph:
        """The steps of a run and the order in which they can happen."""
        return graph

    @app.get("/api/runs")
    def read_runs(
        state: State | None = None, limit: Annotated[int, Query(ge=1, le=MAX_RUNS)] = 100
    ) -> RunList:
        """What needs a person comes first, and the newest first in each state."""
        with open_runs() as runs:
            found = runs.all()
        counts = {name: sum(run.state == name for run in found) for name in STATES}
        shown = [run for run in found if state is None or run.state == state][:limit]
        return _clean(RunList(runs=shown, counts=counts), clean)

    @app.get("/api/runs/{run_id}")
    def read_run(run_id: Annotated[str, Path(pattern=r"^[\w-]{1,64}$")]) -> RunDetails:
        """One run and its steps, while it works and after it ended."""
        with open_runs() as runs:
            found = runs.find(run_id)
        if found is None:
            raise HTTPException(404, f"there is no run {run_id}")
        run, steps = found
        return _clean(RunDetails(run=run, steps=steps), clean)

    return app


class OnlyThisSite:
    """Refuse a request that another site sent, or that arrived with another name of this machine."""

    def __init__(self, app: ASGIApp, port: int) -> None:
        self.app = app
        self.hosts = {f"{HOST}:{port}", f"localhost:{port}"}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(HEADERS)
            await send(message)

        app = self.app
        if problem := self._problem(Headers(scope=scope)):
            app = JSONResponse({"detail": problem}, 403)
        await app(scope, receive, send_with_headers)

    def _problem(self, headers: Headers) -> str:
        host = headers.getlist("host")
        # A site can make its own name point to this machine (DNS rebinding).
        if len(host) != 1 or host[0].lower() not in self.hosts:
            return "this address is not the one of platform.ai"
        site = headers.get("sec-fetch-site")
        if site is not None:
            # "same-site" is another port of this machine. "none" is an address that the person typed.
            allowed = site in ("same-origin", "none")
        else:
            # An old browser, or a program that is not one and sends no origin.
            origin = headers.get("origin")
            allowed = origin is None or origin == f"http://{host[0].lower()}"
        return "" if allowed else "another site sent this request"


def _clean(answer: Answer, clean: Callable[[str], str]) -> Answer:
    """The records are already clean. This is for the ones that are older than a key."""

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return clean(value)
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        return value

    return type(answer).model_validate(walk(answer.model_dump()))


@contextmanager
def listen(port: int) -> Iterator[socket.socket]:
    """Only programs of this machine can connect."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if sys.platform != "win32":
            # On Windows this would let two programs share the port. In the others, it only
            # avoids to wait after a restart.
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((HOST, port))
            listener.listen()
        except OSError as error:
            raise AgentError(f"cannot listen on {HOST}:{port}: {error.strerror}") from error
        yield listener


def serve(app: FastAPI, port: int = PORT) -> None:
    """Until the person presses Ctrl+C."""
    config = uvicorn.Config(
        app, log_level="warning", access_log=False, server_header=False, proxy_headers=False
    )
    # uvicorn ends in order, and then raises it again.
    with listen(port) as listener, suppress(KeyboardInterrupt):
        say(f"Listening on http://{HOST}:{port}. Press Ctrl+C to stop.")
        uvicorn.Server(config).run(sockets=[listener])
