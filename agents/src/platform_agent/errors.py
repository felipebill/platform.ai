"""Errors that end a run with a message instead of a traceback."""

# Too many requests, a timeout, or a server in trouble.
_TEMPORARY_STATUS = frozenset({408, 429, 500, 502, 503, 504, 529})


class AgentError(Exception):
    """The run failed."""


class Refused(AgentError):
    """A guardrail stopped the run on purpose."""


class Cancelled(AgentError):  # noqa: N818 - it is not an error
    """A person cancelled the run, so it never starts again."""


class Paused(AgentError):  # noqa: N818 - it is not an error
    """A person paused all the agents. The run goes on from its last step when the pause ends."""


class RunLimitError(AgentError):
    """The run used all it can, with all its attempts. Trying again would stop in the same place."""


class NoTimeError(RunLimitError):
    """The time ended, so nothing else starts, not even the publishing of what is ready."""


class GateStopped(AgentError):  # noqa: N818 - it is not an error
    """A gate of the pipeline did not accept the work in its last round, so the run ends without a change."""


class ServiceError(AgentError):
    """Another service failed. Its text can have internal details, so it is never published."""


class NoBudgetError(ServiceError):
    """The virtual key or the account of the provider cannot spend more."""


class TemporaryError(ServiceError):
    """The same request may work in a moment. Nothing else is tried again."""


def is_temporary(status: int) -> bool:
    return status in _TEMPORARY_STATUS


class NotWaitingError(AgentError):
    """The run does not ask about this plan, or does not ask any more."""


class ChangedError(AgentError):
    """What the person saw is not what is there now, so nothing was written."""
