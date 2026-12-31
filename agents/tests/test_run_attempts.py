"""Who worked in each attempt of a run, and with which code.

The tests with a database need TEST_DATABASE_URL, an empty one, and TEST_REDIS_URL. The CI sets them.
"""

import os
import subprocess
from pathlib import Path

import pytest
from platform_agent import cli, run_attempts
from platform_agent.errors import AgentError, Cancelled, Paused
from platform_agent.locks import TaskLost
from platform_agent.log import context
from platform_agent.run_attempts import IMAGE_COMMIT, Code, code_version, open_run_attempts, worker_name
from platform_agent.runs import open_runs
from platform_agent.spending import open_model_calls
from platform_agent.tokens import Tokens
from platform_agent.writes import open_writes
from test_checkpoints import DATABASE_URL, continue_run, saved, stop  # noqa: F401 - a fixture
from test_locks import client  # noqa: F401 - a fixture
from test_run import SIMPLE, gateway, use  # noqa: F401 - a fixture
from test_source import requests  # noqa: F401 - a fixture
from test_worker import needs_services, run_of, work  # noqa: F401 - a fixture

needs_postgres = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL is not set")
COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture(autouse=True)
def code(monkeypatch):
    """Gives how to become another process, from another image."""
    code_version.cache_clear()

    def change(commit, name="worker-1"):
        code_version.cache_clear()
        monkeypatch.setenv(IMAGE_COMMIT, commit)
        monkeypatch.setattr(run_attempts.socket, "gethostname", lambda: name)

    yield change
    code_version.cache_clear()


@pytest.fixture
def attempts():
    with open_run_attempts(DATABASE_URL) as found, open_model_calls(DATABASE_URL):
        found.connection.execute("DELETE FROM run_attempts")
        yield found


@pytest.fixture
def repository(tmp_path, monkeypatch):
    """A repository with one file of the agents."""
    monkeypatch.delenv(IMAGE_COMMIT, raising=False)
    # As inside a hook of git, which must not change the answer.
    monkeypatch.setenv("GIT_DIR", "/nothing")
    folder = tmp_path / "agents"
    folder.mkdir()
    (folder / "code.py").write_text("1\n")
    monkeypatch.setattr(run_attempts, "CODE", folder)
    monkeypatch.setattr(run_attempts, "__file__", str(folder / "code.py"))

    def git(*arguments):
        env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        author = ("-c", "user.name=a", "-c", "user.email=a@example.com", "-c", "commit.gpgsign=false")
        found = subprocess.run(  # noqa: S603
            ["git", *author, *arguments],  # noqa: S607
            cwd=tmp_path, env=env, check=True, capture_output=True, text=True,
        )  # fmt: skip
        return found.stdout.strip()

    git("init", "--quiet")
    return git


def test_the_commit_comes_from_the_repository(repository, tmp_path):
    repository("add", ".")
    repository("commit", "--quiet", "-m", "first")
    commit = repository("rev-parse", "HEAD")
    assert code_version() == Code(commit)

    # What the process already read does not change with the files.
    (tmp_path / "agents" / "new.py").write_text("2\n")
    assert code_version() == Code(commit)
    code_version.cache_clear()
    assert code_version() == Code(commit, has_changes=True)

    # The pages are not the code of a run.
    (tmp_path / "agents" / "new.py").unlink()
    (tmp_path / "ui.ts").write_text("3\n")
    code_version.cache_clear()
    assert code_version() == Code(commit)


def test_the_commit_of_another_repository_is_not_ours(repository, tmp_path):
    """As with a package that is installed in the folder of another project."""
    (tmp_path / "other.py").write_text("1\n")
    repository("add", "other.py")
    repository("commit", "--quiet", "-m", "first")
    assert code_version() == Code(None)


def test_without_git_nobody_knows_the_commit(repository, monkeypatch):
    monkeypatch.setenv("PATH", "")
    assert code_version() == Code(None)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (COMMIT, Code(COMMIT)),
        (f"{COMMIT}-dirty", Code(COMMIT, has_changes=True)),
        ("", Code(None)),
        ("main", Code(None)),
        (COMMIT[:7], Code(None)),
    ],
)
def test_an_image_only_knows_a_whole_commit(code, text, expected):
    code(text)
    assert code_version() == expected


def test_the_name_finds_the_container_or_the_process(code, monkeypatch):
    code("", "3f2a9b1c0d2e")
    assert worker_name() == "3f2a9b1c0d2e"
    monkeypatch.delenv(IMAGE_COMMIT)
    assert worker_name() == f"3f2a9b1c0d2e:{os.getpid()}"


def test_the_script_builds_the_image_with_the_commit(repository, tmp_path):
    folder = tmp_path / "agents"
    script = folder / "up.sh"
    script.write_bytes((Path(cli.__file__).parents[2] / "up.sh").read_bytes())
    (tmp_path / "bin").mkdir()
    docker = tmp_path / "bin" / "docker"
    docker.write_text('#!/bin/sh\necho "$PLATFORM_COMMIT" "$@"\n')
    docker.chmod(0o755)
    env = {"PATH": f"{docker.parent}:{os.environ['PATH']}"}

    def up():
        return subprocess.run(  # noqa: S603
            ["bash", str(script), "worker"],  # noqa: S607
            env=env, check=True, capture_output=True, text=True,
        ).stdout  # fmt: skip

    # A repository without any commit.
    assert up() == " compose up --detach --build worker\n"
    repository("add", "agents")
    repository("commit", "--quiet", "-m", "first")
    commit = repository("rev-parse", "HEAD")
    assert up() == f"{commit} compose up --detach --build worker\n"
    (folder / "code.py").write_text("2\n")
    assert up() == f"{commit}-dirty compose up --detach --build worker\n"


@needs_postgres
def test_an_attempt_stays_after_the_next_one_starts(attempts, code):
    code(COMMIT)
    first = attempts.start("1-a", "worker")
    code(f"{COMMIT}-dirty", "worker-2")
    second = attempts.start("1-a", "worker")
    attempts.end(second, "failed", "GitHub is down")
    # Only its first end counts.
    attempts.end(second, "finished")
    old, new = attempts.of_run("1-a")
    assert (old.id, old.number, old.worker, old.commit, old.has_changes) == (
        first.id, 1, "worker-1", COMMIT, False,
    )  # fmt: skip
    # Its worker never said how it ended, so nobody knows when.
    assert (old.state, old.ended_at) == ("disappeared", None)
    assert (new.number, new.worker, new.commit, new.has_changes) == (2, "worker-2", COMMIT, True)
    assert (new.state, new.reason) == ("failed", "GitHub is down")
    assert new.ended_at >= new.started_at
    # The ids follow the order of time.
    assert first.id.version == 7
    assert first.id < second.id

    # It lost its lock and was still working, so it says how it ended.
    attempts.end(first, "stopped", "the lock was lost")
    assert attempts.of_run("1-a")[0].state == "stopped"


@needs_postgres
def test_the_number_goes_on_from_the_attempts_that_were_not_recorded(attempts):
    assert attempts.start("1-a", "worker", at_least=3).number == 3
    assert attempts.start("1-a", "terminal").number == 4
    # The request does not count what a person did in a terminal.
    assert attempts.start("1-a", "worker", at_least=4).number == 5
    assert attempts.start("2-a", "worker", at_least=1).number == 1


@needs_postgres
@pytest.mark.parametrize(
    ("error", "state", "reason"),
    [
        (AgentError("no"), "failed", "no"),
        (KeyError("a secret"), "failed", "unexpected KeyError"),
        (Cancelled("cancelled"), "cancelled", ""),
        (Paused("paused"), "stopped", "all the agents were paused"),
        (TaskLost("the lock was lost"), "stopped", "the lock was lost"),
        (KeyboardInterrupt(), "stopped", "a person stopped it"),
    ],
)
def test_an_error_says_how_the_attempt_ended(attempts, error, state, reason):
    with pytest.raises(type(error)), attempts.ending(attempts.start("1-a", "terminal")):
        raise error
    [found] = attempts.of_run("1-a")
    assert (found.state, found.reason) == (state, reason)


def ids_of(connection, table, run_id):
    query = f"SELECT DISTINCT attempt_id FROM {table} WHERE run_id = %s"  # noqa: S608
    return {found for (found,) in connection.execute(query, (run_id,))}


@needs_services
def test_a_run_that_continued_in_another_worker_has_both(
    gateway,  # noqa: F811
    work,  # noqa: F811
    requests,  # noqa: F811
    attempts,
    code,
    monkeypatch,
    capsys,
):
    use(monkeypatch, "open_run_attempts", open_run_attempts)
    use(monkeypatch, "open_model_calls", open_model_calls)
    use(monkeypatch, "open_writes", open_writes)
    code(COMMIT)
    gateway.failing_tool = "create_branch"

    def fail_once(*arguments):
        code("", "worker-2")
        gateway.failing_tool = None

    monkeypatch.setattr("platform_agent.attempts.Requests.try_again", fail_once)
    cli.main()
    run_id = run_of(requests, work)
    first, second = attempts.of_run(run_id)
    assert (first.worker, first.commit, first.kind) == ("worker-1", COMMIT, "worker")
    assert (second.worker, second.commit, second.state) == ("worker-2", None, "finished")
    # The model worked in the first one, and the pull request was opened in the second one.
    assert (first.calls, second.calls) == (3, 0)
    assert first.cost > 0
    assert ids_of(requests.connection, "model_calls", run_id) == {first.id}
    assert second.id in ids_of(requests.connection, "github_writes", run_id)

    capsys.readouterr()
    monkeypatch.setattr("sys.argv", ["platform-agent", "versions", run_id])
    cli.main()
    output = capsys.readouterr().out
    assert f"worker worker-1, commit {COMMIT[:12]}, " in output
    assert f"worker worker-2, commit unknown, pipeline simple {SIMPLE.version}, finished\n" in output
    assert "Before the attempts" not in output


@needs_postgres
def test_a_run_in_the_terminal_is_recorded(gateway, saved, attempts, code, capsys, monkeypatch):  # noqa: F811
    code(f"{COMMIT}-dirty")
    gateway.failing_tool = "create_branch"
    run_id = stop(capsys, "GitHub is down")
    gateway.failing_tool = None
    continue_run(monkeypatch, run_id)
    first, second = attempts.of_run(run_id)
    assert (first.kind, first.state, first.reason) == ("terminal", "failed", "GitHub is down")
    assert (second.kind, second.state, second.number) == ("terminal", "finished", 2)
    assert second.has_changes
    # There is nothing left to do, so nobody worked.
    continue_run(monkeypatch, run_id)
    assert len(attempts.of_run(run_id)) == 2


@needs_postgres
def test_a_call_without_an_attempt_is_unknown(attempts):
    with open_model_calls(DATABASE_URL) as calls:
        calls.connection.execute("DELETE FROM model_calls WHERE run_id = '1-a'")
        calls.add("1-a", "coder", "model", Tokens(1), 0.1, "v1")
        record = attempts.start("1-a", "worker")
        with context(attempt_id=str(record.id)):
            calls.add("1-a", "coder", "model", Tokens(1), 0.2, "v1")
        assert [use.attempt_id for use in calls.uses("1-a")] == [None, record.id]
    [found] = attempts.of_run("1-a")
    assert (found.calls, found.cost) == (1, 0.2)


@needs_postgres
def test_only_a_run_that_works_has_an_attempt_that_works(attempts):
    with open_runs(DATABASE_URL, lambda keys: None) as runs:
        found = lambda state: type("Run", (), {"id": "1-a", "state": state})  # noqa: E731
        assert runs.attempts(found("finished")) == []
        attempts.start("1-a", "worker")
        runs.connection.rollback()
        assert runs.attempts(found("running"))[0].state == "running"
        assert runs.attempts(found("stopped"))[0].state == "disappeared"
