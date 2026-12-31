"""The local API and the pages that read it (ADR 0007). It changes little: the answer to a plan, a run that
stopped, the pause of all the agents, and an agent, which goes through a pull request.

Any page that is open in the browser can send a request to this machine. So being local is not a
protection, and `OnlyThisSite` refuses what does not come from our own address.
"""

import json
import socket
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from pathlib import Path as FilePath
from typing import Annotated, Any, Protocol, Self, TypeVar

import uvicorn
from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    TypeAdapter,
    model_validator,
)
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .answers import Answer
from .approvals import PlanToAnswer, read_plans
from .continuing import Continued, Stop, read_stop
from .definitions import MAX_LIMITS, DefinitionFile, read_definitions
from .details import StepDetails
from .editing import AgentChange, AgentForm, OpenedPullRequest
from .errors import AgentError, ChangedError, NotWaitingError, ServiceError
from .guardrails import ALLOWED_TOOLS, MAX_FILE_BYTES
from .log import say, warn
from .messages import MAX_MESSAGES, Conversation
from .pauses import Pause, find_pause
from .pipeline import BEFORE_THE_FILES, Kind, Pipeline
from .results import AgentResults, read_results
from .run_attempts import RunAttempt
from .runs import STATES, Run, Runs, State, Step
from .status import Queue, read_queue
from .writes import WriteList, WriteState, list_writes

HOST = "127.0.0.1"
PORT = 4100
# Built from the folder `ui/` of the repository. In the image it is in the same place, from the root.
PAGES = FilePath(__file__).resolve().parents[3] / "ui" / "dist"
MAX_RUNS = 500
MAX_WRITES = 500
MAX_STEPS = 10_000
MAX_ANSWER = 4000

RunId = Annotated[str, Path(pattern=r"^[\w-]{1,64}$")]
AgentName = RunId
# The largest number of the database.
MessageNumber = Annotated[int, Query(ge=0, le=2**31 - 1)]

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


Read = TypeVar("Read")


CHANGED: dict[int | str, dict[str, Any]] = {409: {"description": "It changed on GitHub"}}


class PipelineStep(BaseModel):
    name: str
    # Who does the work.
    kind: Kind
    # The supervisor whose team it belongs to. Its guardrails belong to the team too.
    called_by: str | None


class RunPipeline(BaseModel):
    """The one that the run started with, also after its file changed."""

    # Both are empty in a run from before the files.
    name: str | None
    version: str | None
    # Also our own steps, which are not in the file.
    steps: list[PipelineStep]


class RunList(BaseModel):
    runs: list[Run]
    # Of all the runs, also the ones that are not in the list.
    counts: dict[State, int]


class RunDetails(BaseModel):
    run: Run
    pipeline: RunPipeline
    # In order. A step appears again each time that the run comes back to it.
    steps: list[Step]
    # In order. The ones from before they were recorded are not here.
    attempts: list[RunAttempt]
    # Only when it failed or stopped.
    stop: Stop | None


class NewAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    plan: Annotated[str, Field(pattern=r"^[0-9a-f]{8}$")]
    # Strict, so that a text such as "no" is never an approval.
    approved: StrictBool
    text: Annotated[str, Field(max_length=MAX_ANSWER)] = ""

    @model_validator(mode="after")
    def check_reason(self) -> Self:
        if not self.approved and not self.text:
            raise ValueError("a rejection needs a reason")
        return self


class RunToContinue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The code of the stop that the person saw.
    stop: Annotated[str, Field(pattern=r"^\d{1,20}-\d{1,10}-\d{1,10}$")]


class PauseState(BaseModel):
    # Empty when the agents can work.
    pause: Pause | None


class NewPause(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paused: StrictBool


class MaximumLimit(BaseModel):
    name: str
    maximum: float
    # Only the cost can have decimals.
    is_whole: bool


class AgentOptions(BaseModel):
    """What a definition can have. It comes from the guardrails, which also check it."""

    tools: list[str]
    limits: list[MaximumLimit]


class SentAgent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(max_length=100)]
    description: Annotated[str, Field(max_length=500)]
    model: Annotated[str, Field(max_length=200)]
    prompt: Annotated[str, Field(max_length=MAX_FILE_BYTES)]
    tools: Annotated[list[Annotated[str, Field(max_length=100)]], Field(max_length=50)]
    limits: dict[str, StrictInt | StrictFloat]
    base: Annotated[str, Field(pattern=r"^([0-9a-f]{16})?$")]

    def form(self) -> AgentForm:
        return AgentForm(**self.model_dump())


class AgentEditor(Protocol):
    """Reads the agents on GitHub, and opens a pull request to change one."""

    def read(self, name: str) -> AgentForm | None: ...

    def check(self, form: AgentForm) -> AgentChange: ...

    def open(self, form: AgentForm) -> OpenedPullRequest: ...


class SaveAnswer(Protocol):
    def __call__(self, run_id: str, code: str, *, approved: bool, text: str) -> Answer: ...


def create_app(
    open_runs: Callable[[], AbstractContextManager[Runs]],
    clean: Callable[[str], str],
    port: int = PORT,
    pages: FilePath | None = None,
    save_answer: SaveAnswer | None = None,
    continue_run: Callable[[str, str], Continued] | None = None,
    definitions: FilePath | None = None,
    set_pause: Callable[[bool], Pause | None] | None = None,
    editor: AgentEditor | None = None,
) -> FastAPI:
    """`clean` takes the keys and tokens out of a text. `pages` is the folder with the built pages,
    and `definitions` the one with the agents.

    Only `save_answer`, `continue_run`, `set_pause` and `editor` change something. The first one gives
    back the answer that counts, and `set_pause` the pause that is there now.
    """
    # The page with the documentation would load its scripts from another site.
    app = FastAPI(title="platform.ai", docs_url=None, redoc_url=None, openapi_url="/api/openapi.json")
    app.add_middleware(OnlyThisSite, port=port)

    @app.exception_handler(ServiceError)
    @app.exception_handler(AgentError)
    def explain(request: Request, error: AgentError) -> JSONResponse:
        # Its text can have internal details, so it goes only to the terminal.
        warn(str(error))
        return JSONResponse({"detail": "a service did not answer. The terminal says why"}, 503)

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
            attempts = runs.attempts(run)
            stop = read_stop(runs, run)
            pipeline = _pipeline(runs.pipeline(run))
        details = RunDetails(run=run, pipeline=pipeline, steps=steps, attempts=attempts, stop=stop)
        return _clean(details, clean)

    @app.get("/api/runs/{run_id}/steps/{number}")
    def read_step(run_id: RunId, number: Annotated[int, Path(ge=1, le=MAX_STEPS)]) -> StepDetails:
        """What one step received and did. The first step of the run is number 1."""
        with open_runs() as runs:
            found = runs.details(run_id, number)
        if found is None:
            raise HTTPException(404, f"the run {run_id} has no step {number}")
        return _clean(found, clean)

    @app.get("/api/queue")
    def read_tasks_of_workers(limit: Annotated[int, Query(ge=1, le=MAX_RUNS)] = MAX_RUNS) -> Queue:
        """What the workers do, what waits for them and what failed. It reads Postgres, and never Kafka."""
        with open_runs() as runs:
            found = read_queue(runs.connection, runs.find_held, limit)
        return _clean(found, clean)

    @app.get("/api/agents")
    def read_agents() -> list[DefinitionFile]:
        """The definition of each agent, or what is wrong with its file."""
        found = read_definitions(definitions) if definitions else []
        return _clean(found, clean, list[DefinitionFile])

    @app.get("/api/agent-options")
    def read_agent_options() -> AgentOptions:
        """The tools and the maximum limits that an agent can have."""
        limits = [
            MaximumLimit(name=name, maximum=maximum, is_whole=name != "max_cost")
            for name, maximum in MAX_LIMITS.items()
        ]
        return AgentOptions(tools=sorted(ALLOWED_TOOLS), limits=limits)

    @app.get("/api/agents/{agent}/form", responses=CHANGED)
    def read_agent_form(agent: AgentName) -> AgentForm:
        """The agent as it is on GitHub, which can be newer than the one of this machine."""
        with _changed(clean):
            found = _only_with(editor).read(agent)
        if found is None:
            raise HTTPException(404, f"there is no agent {agent} on GitHub")
        return _clean(found, clean)

    @app.post("/api/agents/check", responses=CHANGED)
    def check_agent(sent: SentAgent) -> AgentChange:
        """What is wrong in each field or, if nothing is, the changes of each file. It writes nothing."""
        with _changed(clean):
            return _clean(_only_with(editor).check(sent.form()), clean)

    @app.post("/api/agents", responses=CHANGED)
    def change_agent(sent: SentAgent) -> OpenedPullRequest:
        """Open a pull request that creates or changes an agent. Nothing else is written."""
        found = _only_with(editor)
        with _changed(clean):
            if problems := found.check(sent.form()).problems:
                text = "; ".join(f"{one.field}: {one.text}" if one.field else one.text for one in problems)
                raise HTTPException(422, clean(text))
            return found.open(sent.form())

    @app.get("/api/agents/{agent}/results")
    def read_agent_results(agent: AgentName) -> AgentResults:
        """What each version of the agent did in its runs. An agent without a file can still have some."""
        files = read_definitions(definitions) if definitions else []
        with open_runs() as runs:
            found = read_results(runs, agent, files)
        return _clean(found, clean)

    @app.get("/api/writes")
    def read_writes(
        run: RunId | None = None,
        agent: Annotated[str | None, Query(max_length=64, pattern=r"^[\w-]*$")] = None,
        state: WriteState | None = None,
        limit: Annotated[int, Query(ge=1, le=MAX_WRITES)] = 100,
    ) -> WriteList:
        """All that was written to GitHub. An empty `agent` is the source, which has none."""
        with open_runs() as runs:
            found = list_writes(runs.connection, run_id=run, agent=agent, state=state, limit=limit)
        return _clean(found, clean)

    @app.get("/api/pause")
    def read_pause() -> PauseState:
        """Whether all the agents are paused, since when and by whom."""
        with open_runs() as runs:
            found = find_pause(runs.connection)
        return _clean(PauseState(pause=found), clean)

    @app.post("/api/pause")
    def pause_or_unpause(sent: NewPause) -> PauseState:
        """Two people can do the same at once. The first pause stays, and the answer is what is there now."""
        if set_pause is None:
            raise HTTPException(405, "this server only reads")
        return _clean(PauseState(pause=set_pause(sent.paused)), clean)

    @app.get("/api/plans")
    def read_all_plans() -> list[PlanToAnswer]:
        """The plans that wait for a person, and the ones that were answered here in the last days."""
        with open_runs() as runs:
            found = read_plans(runs)
        return _clean(found, clean, list[PlanToAnswer])

    @app.post("/api/runs/{run_id}/answer", responses={409: {"description": "The run does not wait for it"}})
    def answer(run_id: RunId, sent: NewAnswer) -> Answer:
        """Approve a plan, or reject it with a reason. Only the first answer to a plan counts."""
        if save_answer is None:
            raise HTTPException(405, "this server only reads")
        try:
            saved = save_answer(run_id, sent.plan, approved=sent.approved, text=sent.text)
        except NotWaitingError as error:
            raise HTTPException(409, str(error)) from error
        return _clean(saved, clean)

    @app.post("/api/runs/{run_id}/continue", responses={409: {"description": "It cannot continue"}})
    def continue_stopped(run_id: RunId, sent: RunToContinue) -> Continued:
        """Continue a run that stopped, from its last checkpoint. Only once for each stop."""
        if continue_run is None:
            raise HTTPException(405, "this server only reads")
        try:
            return continue_run(run_id, sent.stop)
        except NotWaitingError as error:
            raise HTTPException(409, clean(str(error))) from error

    @app.get("/api/runs/{run_id}/messages")
    def read_messages(
        run_id: RunId,
        after: MessageNumber = 0,
        before: MessageNumber | None = None,
        search: Annotated[str, Query(max_length=200, pattern=r"^[^\x00]*$")] = "",
        limit: Annotated[int, Query(ge=1, le=MAX_MESSAGES)] = 50,
    ) -> Conversation:
        """The first messages after a number or, with `before`, the last ones before it."""
        with open_runs() as runs:
            found = runs.messages(run_id, after=after, before=before, search=search, limit=limit)
            if not found.is_recorded and runs.find(run_id) is None:
                raise HTTPException(404, f"there is no run {run_id}")
        return _clean(found, clean)

    if pages:
        _add_pages(app, pages.resolve())
    return app


def _only_with(editor: AgentEditor | None) -> AgentEditor:
    if editor is None:
        raise HTTPException(405, "this server only reads")
    return editor


@contextmanager
def _changed(clean: Callable[[str], str]) -> Iterator[None]:
    try:
        yield
    except ChangedError as error:
        raise HTTPException(409, clean(str(error))) from error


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
        if problem := self._problem(Headers(scope=scope), scope["path"], scope["method"]):
            app = JSONResponse({"detail": problem}, 403)
        await app(scope, receive, send_with_headers)

    def _problem(self, headers: Headers, path: str, method: str) -> str:
        host = headers.getlist("host")
        # A site can make its own name point to this machine (DNS rebinding).
        if len(host) != 1 or host[0].lower() not in self.hosts:
            return "this address is not the one of platform.ai"
        if method not in ("GET", "HEAD"):
            return self._problem_of_change(headers, host[0].lower())
        site = headers.get("sec-fetch-site")
        if site is not None:
            # "same-site" is another port of this machine. "none" is an address that the person typed.
            allowed = site in ("same-origin", "none") or self._is_link(headers, path)
        else:
            # An old browser, or a program that is not one and sends no origin.
            origin = headers.get("origin")
            allowed = origin is None or origin == f"http://{host[0].lower()}"
        return "" if allowed else "another site sent this request"

    def _problem_of_change(self, headers: Headers, host: str) -> str:
        """Only our own page can change something, so a request that does not say its origin is refused."""
        site = headers.get("sec-fetch-site")
        # A browser without the first header still sends the second one.
        is_ours = site == "same-origin" if site is not None else headers.get("origin") == f"http://{host}"
        if not is_ours:
            return "only the page of platform.ai can do this"
        # A form of another page cannot send this type.
        is_json = headers.get("content-type", "").partition(";")[0].strip().lower() == "application/json"
        return "" if is_json else "the body must be application/json"

    def _is_link(self, headers: Headers, path: str) -> bool:
        """The person clicked on a link to a page, such as one on GitHub. A page has no data of its own."""
        is_page = headers.get("sec-fetch-mode") == "navigate" and headers.get("sec-fetch-dest") == "document"
        return is_page and not path.startswith("/api")


def _clean(answer: Read, clean: Callable[[str], str], kind: Any = None) -> Read:
    """The records are already clean. This is for the ones that are older than a key."""

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            return clean(value)
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        if isinstance(value, list):
            return [walk(item) for item in value]
        return value

    adapter = TypeAdapter(kind or type(answer))
    return adapter.validate_python(walk(adapter.dump_python(answer)))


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


def _pipeline(used: Pipeline | None) -> RunPipeline:
    nodes = (used or BEFORE_THE_FILES).nodes
    return RunPipeline(
        name=used.name if used else None,
        version=used.version if used else None,
        steps=[PipelineStep(name=node.name, kind=node.kind, called_by=node.called_by) for node in nodes],
    )
