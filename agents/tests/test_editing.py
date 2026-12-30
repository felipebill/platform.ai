"""Create and change agents from the pages, with a small GitHub and without a database."""

import os
import re
from contextlib import nullcontext

import pytest
from fastapi.testclient import TestClient
from platform_agent import api, cli, guardrails
from platform_agent.definitions import MAX_LIMITS, load_named_agent
from platform_agent.hiding import hide_secrets
from test_run import gateway  # noqa: F401 - a fixture

FOLDER = "agents/definitions"
KEY = "sk-virtual-platform"
DEFINITION = (cli.DEFINITIONS_DIR / "docs-writer.yaml").read_text(encoding="utf-8")
PROMPT = (cli.DEFINITIONS_DIR / "docs-writer.md").read_text(encoding="utf-8")
NEW = {
    "name": "tester",
    "description": "Writes tests: the ones that are missing",
    "model": "default",
    "prompt": "# Tester\r\n\r\nWrite é tests.",
    "tools": ["get_file_contents"],
    "limits": {"max_cost": 0.5, "max_attempts": 2},
    "base": "",
}


@pytest.fixture
def github(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "DEFAULT_REPO", "me/app")
    files = {f"{FOLDER}/docs-writer.yaml": DEFINITION, f"{FOLDER}/docs-writer.md": PROMPT}
    gateway.commits["c0"] = {"README.md": "# Demo\n", **files}
    return gateway


@pytest.fixture
def page(github):
    """What the page sends to the server."""
    app = api.create_app(
        lambda: nullcontext(None),
        lambda text: hide_secrets(text, [KEY]),
        definitions=cli.DEFINITIONS_DIR,
        editor=cli._Editor(dict(os.environ), [KEY]),
    )
    headers = {"Sec-Fetch-Site": "same-origin"}
    with TestClient(app, base_url=f"http://127.0.0.1:{api.PORT}", headers=headers) as client:
        yield client


def problems(page, **changes):
    answer = page.post("/api/agents/check", json={**NEW, **changes})
    assert answer.status_code == 200, answer.text
    return {found["field"]: found["text"] for found in answer.json()["problems"]}


def change_main(github, path, text):
    github.commits["newer"] = {**github.commits[github.branches["main"]], path: text}
    github.branches["main"] = "newer"


def test_an_agent_of_the_page_can_run_after_the_merge(page, github, tmp_path):
    preview = page.post("/api/agents/check", json=NEW).json()
    assert [file["path"] for file in preview["files"]] == [f"{FOLDER}/tester.yaml", f"{FOLDER}/tester.md"]
    assert preview["files"][0]["diff"].startswith("--- /dev/null")
    assert github.writes == []

    opened = page.post("/api/agents", json=NEW)
    assert opened.json() == {"number": 50, "url": "https://github.com/me/app/pull/50"}
    assert github.writes == ["create_branch", "push_files", "create_pull_request"]
    # `main` is the same, and nothing was saved on this machine.
    assert github.branches["main"] == "c0"
    assert not (cli.DEFINITIONS_DIR / "tester.yaml").exists()
    [pull] = github.pulls
    assert pull["title"] == "feat(agents): add the agent tester"

    # The merge.
    for path, text in github.commits[github.branches[pull["branch"]]].items():
        if path.startswith(FOLDER):
            (tmp_path / path.rpartition("/")[2]).write_text(text, encoding="utf-8")
    agent = load_named_agent(tmp_path, "tester")
    assert (agent.name, agent.model, agent.tools) == ("tester", "default", ("get_file_contents",))
    assert agent.description == NEW["description"]
    assert agent.prompt == "# Tester\n\nWrite é tests.\n"
    assert agent.limits == NEW["limits"]


def test_a_second_click_opens_one_pull_request(page, github):
    first, second = (page.post("/api/agents", json=NEW).json() for _ in range(2))
    assert first == second
    assert len(github.pulls) == 1
    github.pulls[0]["state"] = "closed"
    answer = page.post("/api/agents", json=NEW)
    assert answer.status_code == 409
    assert "#50, which was closed" in answer.text


def test_the_pull_request_is_completed_after_a_lost_answer(page, github):
    github.interrupt = ("push_files", "timeout")
    assert page.post("/api/agents", json=NEW).status_code == 503
    assert page.post("/api/agents", json=NEW).status_code == 200
    assert github.writes == ["create_branch", "push_files", "create_pull_request"]


def test_an_edit_changes_only_what_is_different(page, github):
    form = page.get("/api/agents/docs-writer/form").json()
    assert form["prompt"] == PROMPT
    assert form["limits"]["max_cost"] == 0.25
    # Nothing to publish.
    answer = page.post("/api/agents/check", json=form).json()
    assert answer == {"problems": [{"field": "", "text": "nothing changed"}], "files": []}

    form["limits"]["max_cost"] = 0.5
    [file] = page.post("/api/agents/check", json=form).json()["files"]
    assert file["path"] == f"{FOLDER}/docs-writer.yaml"
    assert re.findall(r"^[+-] .*", file["diff"], re.MULTILINE) == ["-  max_cost: 0.25", "+  max_cost: 0.5"]
    assert page.post("/api/agents", json=form).status_code == 200
    assert github.pulls[0]["title"] == "feat(agents): change the agent docs-writer"
    changed = github.commits[github.branches[github.pulls[0]["branch"]]]
    assert changed[f"{FOLDER}/docs-writer.md"] == PROMPT


@pytest.mark.parametrize("path", ["docs-writer.yaml", "docs-writer.md"])
def test_an_old_page_does_not_overwrite_a_newer_file(page, github, path):
    form = page.get("/api/agents/docs-writer/form").json()
    form["description"] = "Writes"
    form["prompt"] = "Write."
    text = DEFINITION.replace("0.25", "0.3") if path.endswith("yaml") else PROMPT + "More.\n"
    change_main(github, f"{FOLDER}/{path}", text)
    for address in ("/api/agents/check", "/api/agents"):
        answer = page.post(address, json=form)
        assert answer.status_code == 409
        assert "changed on GitHub after you opened this page" in answer.text
    assert github.writes == []


def test_a_change_of_main_at_the_last_moment_is_seen(page, github, monkeypatch):
    form = {**page.get("/api/agents/docs-writer/form").json(), "description": "Writes"}
    create = cli.Repository.create_branch

    def create_late(self, branch):
        change_main(github, f"{FOLDER}/docs-writer.md", "Newer.\n")
        return create(self, branch)

    monkeypatch.setattr(cli.Repository, "create_branch", create_late)
    assert page.post("/api/agents", json=form).status_code == 409
    assert github.writes == ["create_branch"]
    assert github.pulls == []


def test_a_new_agent_does_not_replace_another(page, github):
    answer = page.post("/api/agents", json={**NEW, "name": "docs-writer"})
    assert answer.status_code == 409
    # A prompt that another agent can be using.
    change_main(github, f"{FOLDER}/tester.md", "Shared.\n")
    assert page.post("/api/agents/check", json=NEW).status_code == 409
    assert github.writes == []


@pytest.mark.parametrize(
    ("changes", "field", "text"),
    [
        ({"tools": ["push_files"]}, "tools", "push_files"),
        ({"limits": {"max_cost": guardrails.MAX_COST + 0.01}}, "limits.max_cost", "between 0 and 1.0"),
        ({"limits": {"max_attempts": 1.5}}, "limits.max_attempts", "an integer"),
        ({"limits": {"other": 1}}, "limits", "unknown"),
        ({"name": "../coder"}, "name", "small letters"),
        ({"name": "Coder"}, "name", "small letters"),
        ({"name": ""}, "name", "small letters"),
        ({"name": "platform"}, "name", "the key that writes"),
        ({"description": " "}, "description", "non-empty"),
        ({"model": ""}, "model", "non-empty"),
        ({"prompt": "\n"}, "prompt", "non-empty"),
        ({"prompt": f"Use {KEY}."}, "prompt", "a key or a token"),
        ({"prompt": "Read \u202e this."}, "", "control characters"),
    ],
)
def test_the_server_refuses_what_is_not_valid(page, github, changes, field, text):
    assert text in problems(page, **changes)[field]
    answer = page.post("/api/agents", json={**NEW, **changes})
    assert answer.status_code == 422
    assert KEY not in answer.text
    assert github.writes == []


def test_all_the_problems_come_together(page):
    found = problems(page, name="", model="", limits={"max_cost": 9, "max_changes": 99})
    assert set(found) == {"name", "model", "limits.max_cost", "limits.max_changes"}


def test_the_options_are_the_ones_of_the_guardrails(page):
    options = page.get("/api/agent-options").json()
    assert set(options["tools"]) == guardrails.ALLOWED_TOOLS
    assert {limit["name"]: limit["maximum"] for limit in options["limits"]} == MAX_LIMITS


def test_a_form_that_cannot_be_opened(page, github):
    assert page.get("/api/agents/other/form").status_code == 404
    change_main(github, f"{FOLDER}/docs-writer.yaml", "name: [")
    answer = page.get("/api/agents/docs-writer/form")
    assert answer.status_code == 409
    assert "not valid" in answer.text


def test_another_site_cannot_change_an_agent(page, github):
    for address in ("/api/agents/check", "/api/agents"):
        assert page.post(address, json=NEW, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert github.writes == []
