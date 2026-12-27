"""The tasks that wait for a worker, and the ones that failed, in Kafka (ADR 0005)."""

from confluent_kafka import KafkaException, Producer

from .errors import TemporaryError
from .events import RequestEvent

TASKS = "agent.tasks"
FAILED_TASKS = "agent.tasks.failed"
DEFAULT_SERVERS = "127.0.0.1:9092"
PUBLISH_SECONDS = 10


class TaskQueue:
    def __init__(self, servers: str = DEFAULT_SERVERS, topic: str = TASKS) -> None:
        self.topic = topic
        self.producer = Producer(
            {
                "bootstrap.servers": servers,
                # Docker publishes the port only in IPv4, and Windows tries IPv6 first for "localhost".
                "broker.address.family": "v4",
                # A retry inside the client must not write the message twice.
                "enable.idempotence": True,
                "message.timeout.ms": PUBLISH_SECONDS * 1000,
                # The error of the delivery says it, once.
                "log_level": 0,
            }
        )

    def publish(self, event: RequestEvent) -> None:
        """The task key keeps the order of each issue."""
        self._send(event.to_json().encode(), event.task_key.encode())

    def publish_failed(self, value: bytes | None, key: bytes | None, reason: str, **details: object) -> None:
        """The message stays as it was, also when it is not a request. The headers say what happened."""
        headers = {"reason": reason, **details}
        self._send(value, key, [(name, str(text).encode()) for name, text in headers.items()])

    def _send(
        self, value: bytes | None, key: bytes | None, headers: list[tuple[str, bytes]] | None = None
    ) -> None:
        """Returns only after Kafka has the message."""
        errors: list[object] = []
        delivered: list[bool] = []

        def on_delivery(error: object, _: object) -> None:
            (errors if error else delivered).append(error or True)

        try:
            self.producer.produce(
                self.topic, value=value, key=key, headers=headers or [], on_delivery=on_delivery
            )
            self.producer.flush(PUBLISH_SECONDS + 5)
        except KafkaException as error:
            errors.append(error)
        if not delivered:
            reason = errors[0] if errors else "no answer"
            raise TemporaryError(
                f"cannot publish in the topic {self.topic} of Kafka. Is it running? {reason}"
            )
