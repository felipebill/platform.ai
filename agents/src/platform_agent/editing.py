"""Create or change an agent from a form, always through a pull request.

The form starts from the files that are on GitHub now, and not from the ones of this machine. It
is checked by the code that reads the definitions, so what passes here can run after the merge.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256

import yaml

from .coder import diff_file
from .definitions import find_problems, is_prompt_name
from .errors import AgentError, ChangedError
from .github import Repository
from .guardrails import check_contents
from .publisher import BASE_BRANCH
from .writes import Write

FOLDER = "agents/definitions"
_NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
_MAX_NAME = 40


@dataclass(frozen=True)
class AgentForm:
    name: str
    description: str
    model: str
    # The text, and not the name of its file.
    prompt: str
    tools: list[str]
    # Only the ones that are lower than the maximum of the platform.
    limits: dict[str, int | float]
    # Which version of the files the person started from. Empty for a new agent.
    base: str


@dataclass(frozen=True)
class FieldProblem:
    # Such as `model` or `limits.max_cost`. Empty when it is about the whole change.
    field: str
    text: str


@dataclass(frozen=True)
class FileChange:
    path: str
    diff: str


@dataclass(frozen=True)
class AgentChange:
    # With a problem, there are no files.
    problems: list[FieldProblem]
    files: list[FileChange]


@dataclass(frozen=True)
class OpenedPullRequest:
    number: int
    url: str


@dataclass(frozen=True)
class _Current:
    """The two files on GitHub. A new agent has none."""

    definition: str | None = None
    prompt_file: str = ""
    prompt: str | None = None

    @property
    def base(self) -> str:
        return _hash(self.definition, self.prompt_file, self.prompt) if self.definition is not None else ""


def read_form(repository: Repository, name: str) -> AgentForm | None:
    """The agent as it is on GitHub, to start a change. Nothing when it is not there."""
    current = _read(repository, name)
    if current.definition is None:
        return None
    data = _parse(current.definition)
    return AgentForm(
        name,
        data["description"],
        data["model"],
        current.prompt or "",
        data["tools"],
        data["limits"],
        current.base,
    )


def check_change(repository: Repository, form: AgentForm, clean: Callable[[str], str]) -> AgentChange:
    """What is wrong with the form or, if nothing is, how it changes each file. It writes nothing.

    `clean` hides the keys in a text. The repository is public, so a form with one is refused.
    """
    current = _read_the_same(repository, form)
    problems = _find_problems(form, current, clean)
    if problems:
        return AgentChange(problems, [])
    before = _files_of(form.name, current)
    after = _write(form, current)
    changes = [
        FileChange(path, "\n".join(diff_file(path, before.get(path), text))) for path, text in after.items()
    ]
    return AgentChange([], changes)


def open_pull_request(
    repository: Repository, form: AgentForm, clean: Callable[[str], str]
) -> OpenedPullRequest:
    """The same form gives the same branch, so sending it twice opens one pull request."""
    current = _read_the_same(repository, form)
    if problems := _find_problems(form, current, clean):
        raise AgentError("; ".join(problem.text for problem in problems))
    files = _write(form, current)
    branch = f"agent-definition/{form.name}-{_hash(form.base, files)}"
    if found := repository.pull_request_from(branch):
        if not found.is_open:
            raise ChangedError(f"this same change was in the pull request #{found.number}, which was closed")
        repository.confirm(Write("pull request", branch, found.number), found.url)
        return OpenedPullRequest(found.number, found.url)

    is_new = current.definition is None
    title = f"feat(agents): {'add' if is_new else 'change'} the agent {form.name}"
    is_new_branch = repository.create_branch(branch)
    # It starts from the last commit, which can be newer than the files that were read above.
    _read_the_same(repository, form)
    if is_new_branch or not repository.has_files(branch, files):
        repository.commit_files(branch, title, files)
    else:
        repository.confirm_commit(branch)
    opened = repository.create_pull_request(branch, BASE_BRANCH, title, _describe(files, is_new=is_new))
    return OpenedPullRequest(opened.number, opened.url)


def _describe(files: dict[str, str], *, is_new: bool) -> str:
    changed = "\n".join(f"- `{path}`" for path in files)
    return (
        f"{'A new agent' if is_new else 'A change in an agent'}, made by a person in the pages of "
        f"`platform-agent ui`.\n\n{changed}\n\n"
        "After the merge, update your copy of the repository. Then run "
        "`python gateway/scripts/create_key.py`, which gives the agent a key for its model and tools, "
        "and build the image of the workers again."
    )


def _read(repository: Repository, name: str) -> _Current:
    path = f"{FOLDER}/{name}.yaml"
    files = repository.files()
    if path not in files:
        return _Current()
    definition = repository.read(path)
    prompt_file = _parse(definition)["prompt"]
    if f"{FOLDER}/{prompt_file}" not in files:
        raise ChangedError(f"the prompt of {name} is not on GitHub. Correct its files there first")
    return _Current(definition, prompt_file, repository.read(f"{FOLDER}/{prompt_file}"))


def _read_the_same(repository: Repository, form: AgentForm) -> _Current:
    current = _read(repository, form.name) if _is_name(form.name) else _Current()
    if form.base and current.base != form.base:
        raise ChangedError(f"the agent {form.name} changed on GitHub after you opened this page")
    # Its prompt could be the one of another agent.
    taken = {f"{FOLDER}/{form.name}.md"} & set(repository.files()) if not form.base else set()
    if not form.base and (current.definition is not None or taken):
        raise ChangedError(f"there is already an agent, or a prompt, named {form.name}")
    return current


def _parse(definition: str) -> dict:
    """A form cannot show a file that is not valid, and saving it would hide what was wrong."""
    try:
        data = yaml.safe_load(definition)
    except (ValueError, yaml.YAMLError) as error:
        raise ChangedError("the file on GitHub is not valid. Correct it there first") from error
    is_valid = isinstance(data, dict) and not any(find_problems(data)) and is_prompt_name(data["prompt"])
    if not is_valid:
        raise ChangedError("the file on GitHub is not valid. Correct it there first")
    return data


def _is_name(name: str) -> bool:
    return len(name) <= _MAX_NAME and bool(_NAME.fullmatch(name))


def _find_problems(form: AgentForm, current: _Current, clean: Callable[[str], str]) -> list[FieldProblem]:
    problems = []
    if not _is_name(form.name):
        text = f"use up to {_MAX_NAME} small letters, numbers and single hyphens, and start with a letter"
        problems.append(FieldProblem("name", text))
    for field, error in find_problems(_data(form, current)):
        if any(problem.field == field for problem in problems):
            continue
        problems.append(FieldProblem(field, str(error).removeprefix(f"{field}: ")))
    if not form.prompt.strip():
        problems.append(FieldProblem("prompt", "expected non-empty text"))
    for field in ("description", "model", "prompt"):
        text = getattr(form, field)
        if clean(text) != text:
            problems.append(FieldProblem(field, "it has a key or a token, and the repository can be public"))
    if problems:
        return problems
    files = _write(form, current)
    if not files:
        return [FieldProblem("", "nothing changed")]
    try:
        check_contents(files)
    except AgentError as error:
        return [FieldProblem("", str(error))]
    return []


def _data(form: AgentForm, current: _Current) -> dict[str, object]:
    return {
        "name": form.name,
        "description": form.description.strip(),
        "model": form.model.strip(),
        "prompt": current.prompt_file or f"{form.name}.md",
        "tools": form.tools,
        "limits": form.limits,
    }


def _files_of(name: str, current: _Current) -> dict[str, str]:
    if current.definition is None or current.prompt is None:
        return {}
    return {
        f"{FOLDER}/{name}.yaml": current.definition,
        f"{FOLDER}/{current.prompt_file}": current.prompt,
    }


def _write(form: AgentForm, current: _Current) -> dict[str, str]:
    """Only the files that change. One that says the same stays as it is, with its comments."""
    data = _data(form, current)
    files = {}
    if current.definition is None or _parse(current.definition) != data:
        files[f"{FOLDER}/{form.name}.yaml"] = _dump(data)
    # A browser gives only "\n".
    prompt = form.prompt.replace("\r\n", "\n").rstrip() + "\n"
    if current.prompt is None or current.prompt.replace("\r\n", "\n").rstrip() + "\n" != prompt:
        files[f"{FOLDER}/{data['prompt']}"] = prompt
    return files


def _dump(data: dict[str, object]) -> str:
    """In the style of the files that are already there: the tools in one line, and one limit in each."""
    return "".join(
        yaml.safe_dump(
            {key: value},
            default_flow_style=None if key == "tools" else False,
            allow_unicode=True,
            sort_keys=False,
            width=float("inf"),
        )
        for key, value in data.items()
    )


def _hash(*values: object) -> str:
    return sha256(json.dumps(values).encode()).hexdigest()[:16]
