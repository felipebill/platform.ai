"""The local API and the pages that read it (ADR 0007). It only answers questions, and changes nothing.

Any page that is open in the browser can send a request to this machine. So being local is not a
protection, and `OnlyThisSite` refuses what does not come from our own address.
"""

import json
import socket
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from pathlib import Path as FilePath
from typing import Annotated, Any, TypeVar

import uvicorn
from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, TypeAdapter
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .details import StepDetails
from .errors import AgentError, ServiceError
from .graph import describe
from .log import say, warn
from .runs import STATES, Run, Runs, State, Step

HOST = "127.0.0.1"
PORT = 4100
# Built from the folder `ui/` of the repository. In the image it is in the same place, from the root.
PAGES = FilePath(__file__).resolve().parents[3] / "ui" / "dist"
MAX_RUNS = 500
MAX_STEPS = 10_000

RunId = Annotated[str, Path(pattern=r"^[\w-]{1,64}$")]

HEADERS = {
    "Cache-Control": "no-store",
    # Only our own files, so a text from a model or from GitHub can never bring a script.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


Answer = TypeVar("Answer")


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
    open_runs: Callable[[], AbstractContextManager[Runs]],
    clean: Callable[[str], str],
    port: int = PORT,
    pages: FilePath | None = None,
) -> FastAPI:
    """`clean` takes the keys and tokens out of a text. `pages` is the folder with the built pages."""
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
    def read_run(run_id: RunId) -> RunDetails:
        """One run and its steps, while it works and after it ended."""
        with open_runs() as runs:
            found = runs.find(run_id)
        if found is None:
            raise HTTPException(404, f"there is no run {run_id}")
        run, steps = found
        return _clean(RunDetails(run=run, steps=steps), clean)

    @app.get("/api/runs/{run_id}/steps/{number}")
    def read_step(run_id: RunId, number: Annotated[int, Path(ge=1, le=MAX_STEPS)]) -> StepDetails:
        """What one step received and did. The first step of the run is number 1."""
        with open_runs() as runs:
            found = runs.details(run_id, number)
        if found is None:
            raise HTTPException(404, f"the run {run_id} has no step {number}")
        return _clean(found, clean)

    if pages:
        _add_pages(app, pages.resolve())
    return app


def _add_pages(app: FastAPI, folder: FilePath) -> None:
    @app.get("/{path:path}", include_in_schema=False)
    def read_page(path: str) -> FileResponse:
        """A file, or the application, which knows the address of each page."""
        file = (folder / path).resolve()
        if file.is_relative_to(folder) and file.is_file():
            return FileResponse(file)
        # A file that is missing must not look like a page.
        if path.startswith(("api/", "assets/")):
            raise HTTPException(404, "there is nothing here")
        return FileResponse(folder / "index.html")


def openapi() -> str:
    """The description of the API, from which `ui/` makes its types."""
    app = create_app(lambda: nullcontext(None), str)
    return json.dumps(app.openapi(), indent=2) + "\n"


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
        if problem := self._problem(Headers(scope=scope), scope["path"]):
            app = JSONResponse({"detail": problem}, 403)
        await app(scope, receive, send_with_headers)

    def _problem(self, headers: Headers, path: str) -> str:
        host = headers.getlist("host")
        # A site can make its own name point to this machine (DNS rebinding).
        if len(host) != 1 or host[0].lower() not in self.hosts:
            return "this address is not the one of platform.ai"
        site = headers.get("sec-fetch-site")
        if site is not None:
            # "same-site" is another port of this machine. "none" is an address that the person typed.
            allowed = site in ("same-origin", "none") or self._is_link(headers, path)
        else:
            # An old browser, or a program that is not one and sends no origin.
            origin = headers.get("origin")
            allowed = origin is None or origin == f"http://{host[0].lower()}"
        return "" if allowed else "another site sent this request"

    def _is_link(self, headers: Headers, path: str) -> bool:
        """The person clicked on a link to a page, such as one on GitHub. A page has no data of its own."""
        is_page = headers.get("sec-fetch-mode") == "navigate" and headers.get("sec-fetch-dest") == "document"
        return is_page and not path.startswith("/api")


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

    kind = TypeAdapter(type(answer))
    return kind.validate_python(walk(kind.dump_python(answer)))


@contextmanager
def listen(port: int, address: str = HOST) -> Iterator[socket.socket]:
    """By default, only programs of this machine can connect."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if sys.platform != "win32":
            # On Windows this would let two programs share the port. In the others, it only
            # avoids to wait after a restart.
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((address, port))
            listener.listen()
        except OSError as error:
            raise AgentError(f"cannot listen on {address}:{port}: {error.strerror}") from error
        yield listener


def serve(app: FastAPI, port: int = PORT, address: str = HOST) -> None:
    """Until the person presses Ctrl+C."""
    config = uvicorn.Config(
        app, log_level="warning", access_log=False, server_header=False, proxy_headers=False
    )
    # uvicorn ends in order, and then raises it again.
    with listen(port, address) as listener, suppress(KeyboardInterrupt):
        say(f"Open http://{HOST}:{port}. Press Ctrl+C to stop.")
        uvicorn.Server(config).run(sockets=[listener])
