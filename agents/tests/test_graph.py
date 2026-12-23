"""Check that the diagram in the README comes from the workflow."""

import socket
from pathlib import Path

import pytest
from platform_agent import cli, graph
from platform_agent.errors import AgentError

README = Path(__file__).resolve().parents[2] / "README.md"


def test_readme_matches_the_graph(monkeypatch, capsys):
    def unexpected_access(*args, **kwargs):
        pytest.fail("the graph command must not read configuration or open a connection")

    monkeypatch.setattr(cli, "dotenv_values", unexpected_access)
    monkeypatch.setattr(socket.socket, "connect", unexpected_access)
    monkeypatch.setattr("sys.argv", ["platform-agent", "graph"])
    cli.main()
    diagram = capsys.readouterr().out

    readme = README.read_text(encoding="utf-8")
    start, end = "<!-- BEGIN AGENT GRAPH -->", "<!-- END AGENT GRAPH -->"
    assert readme.count(start) == readme.count(end) == 1
    documented, closing, _ = readme.split(start, 1)[1].partition(end)
    assert closing
    assert documented == f"\n\n```mermaid\n{diagram}```\n\n", "Update README.md with platform-agent graph"


@pytest.mark.parametrize("metadata", [{}, {"kind": "unknown"}])
def test_a_step_needs_a_supported_type(monkeypatch, metadata):
    monkeypatch.setattr(graph, "CODE", metadata)
    with pytest.raises(AgentError, match="graph step 'check' must declare a supported type"):
        graph.mermaid()
