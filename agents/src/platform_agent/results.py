"""What each version of an agent did in its runs, for the pages. Nothing here can change it."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg.rows import class_row

from .definitions import DefinitionFile
from .errors import ServiceError
from .runs import Run, Runs, State
from .writes import PullRequestState

# Only the calls say which version worked in a run. When one of them has no cost, the sum would be wrong,
# so it is empty. One that failed to review is not a round.
_RESULTS = """
SELECT m.agent_version AS version, m.run_id, m.started_at, m.cost,
    w.repository, w.pull_request, CASE WHEN w.pull_request IS NOT NULL
        THEN coalesce(p.state, 'unknown') END AS pull_request_state,
    s.reviews
FROM (
    SELECT agent_version, run_id, min(created_at) AS started_at,
        CASE WHEN count(cost) = count(*) THEN sum(cost) END AS cost
    FROM model_calls WHERE agent = %s GROUP BY agent_version, run_id
) m
LEFT JOIN LATERAL (
    SELECT repository, pull_request FROM github_writes
    WHERE run_id = m.run_id AND pull_request IS NOT NULL ORDER BY id DESC LIMIT 1
) w ON true
LEFT JOIN pull_request_states p ON p.repository = w.repository AND p.number = w.pull_request
LEFT JOIN LATERAL (
    SELECT nullif(count(*), 0) AS reviews FROM step_visits
    WHERE run_id = m.run_id AND step = 'review' AND state = 'done'
) s ON true
ORDER BY m.started_at DESC, m.run_id
"""


@dataclass(frozen=True)
class Row:
    version: str | None
    run_id: str
    started_at: datetime
    cost: float | None
    repository: str | None
    pull_request: int | None
    pull_request_state: PullRequestState | None
    reviews: int | None


@dataclass(frozen=True)
class AgentRun:
    """What one version of the agent did in one run."""

    id: str
    # When the agent started to work in it.
    started_at: datetime
    # The state, the issue and the title are empty in the older runs, which have no page.
    state: State | None
    issue: int | None
    title: str
    # Only of this version of the agent, in US$. Empty when the gateway did not say all of it.
    cost: float | None
    repository: str | None
    pull_request: int | None
    # Empty without a pull request.
    pull_request_state: PullRequestState | None
    # How many times the changes were reviewed. Empty when that never happened, or was not recorded.
    reviews: int | None


@dataclass(frozen=True)
class VersionResults:
    # Empty for the runs from before the versions were recorded.
    version: str | None
    # The newest first. A run that used two versions is in both.
    runs: list[AgentRun]


@dataclass(frozen=True)
class AgentResults:
    agent: str
    # The version of the file now. It can have no run yet. Empty when the file is not valid, or is gone.
    current: str | None
    # The one that worked last comes first.
    versions: list[VersionResults]


def read_results(runs: Runs, agent: str, files: Collection[DefinitionFile]) -> AgentResults:
    """A dry run opens no pull request, so it does not count."""
    known = {run.id: run for run in runs.all()}
    versions: dict[str | None, list[AgentRun]] = {}
    for row in _rows(runs.connection, agent):
        run = known.get(row.run_id)
        if not (run and run.dry_run):
            versions.setdefault(row.version, []).append(_agent_run(row, run))
    definition = next((file.definition for file in files if file.name == agent), None)
    return AgentResults(
        agent,
        definition.version if definition else None,
        [VersionResults(version, found) for version, found in versions.items()],
    )


def _agent_run(row: Row, run: Run | None) -> AgentRun:
    return AgentRun(
        id=row.run_id,
        started_at=row.started_at,
        state=run.state if run else None,
        issue=run.issue if run else None,
        title=run.title if run else "",
        cost=row.cost,
        repository=row.repository,
        pull_request=row.pull_request,
        pull_request_state=row.pull_request_state,
        reviews=row.reviews,
    )


def _rows(connection: psycopg.Connection, agent: str) -> list[Row]:
    try:
        with connection.cursor(row_factory=class_row(Row)) as cursor:
            return cursor.execute(_RESULTS, (agent,)).fetchall()
    except psycopg.Error as error:
        raise ServiceError(f"cannot read the results in the database: {error}") from error
