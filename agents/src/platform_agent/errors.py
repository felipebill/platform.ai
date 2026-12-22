"""Errors that end a run with a message instead of a traceback."""


class AgentError(Exception):
    """The run failed."""


class Refused(AgentError):
    """A guardrail stopped the run on purpose."""
