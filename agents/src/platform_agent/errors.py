"""Errors that end a run with a message instead of a traceback."""

# Too many requests, a timeout, or a server in trouble.
_TEMPORARY_STATUS = frozenset({408, 429, 500, 502, 503, 504, 529})


class AgentError(Exception):
    """The run failed."""


class Refused(AgentError):
    """A guardrail stopped the run on purpose."""


class ServiceError(AgentError):
    """Another service failed. Its text can have internal details, so it is never published."""


class NoBudgetError(ServiceError):
    """The virtual key or the account of the provider cannot spend more."""


class TemporaryError(ServiceError):
    """The same request may work in a moment. Nothing else is tried again."""


def is_temporary(status: int) -> bool:
    return status in _TEMPORARY_STATUS
