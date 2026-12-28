"""From a source to the queue, without losing a request or publishing it again (ADR 0005).

Postgres and Kafka cannot be written at once. So a request is first recorded, then published,
and then marked as published. After a stop in the middle it can be published twice, and the
record tells the worker that it is the same one.
"""

from collections.abc import Callable

from .attempts import Requests
from .events import RequestEvent, Source


def take_requests(
    source: Source,
    requests: Requests,
    publish: Callable[[RequestEvent], None],
    new_run_id: Callable[[RequestEvent], str],
) -> None:
    """Record what is new in the source, and publish all that waits."""
    for event in source.read_requests():
        requests.add(event, new_run_id(event))
    while requests.publish_next(publish):
        pass
