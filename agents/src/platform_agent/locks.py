"""Keep two workers away from the same issue, with a lock in Redis (ADR 0005).

A lock ends by itself when its worker disappears, and it can be lost: Redis keeps nothing on
disk. So the worker checks it before each write, and the attempt in Postgres is checked too.
"""

import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import redis

from .errors import AgentError, TemporaryError
from .log import warn

# How long the lock stays after its worker disappears, and how often a live worker renews it.
LOCK_SECONDS = 60
RENEW_SECONDS = 20

# Each one is a script, because nobody can change the lock between its two commands.
# An answer can get lost after Redis set the lock, so asking again with the same token is not an error.
_ACQUIRE = """
local owner = redis.call('GET', KEYS[1])
if owner and owner ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[2])
return 1
"""
_RENEW = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
return redis.call('PEXPIRE', KEYS[1], ARGV[2])
"""
_RELEASE = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
return redis.call('DEL', KEYS[1])
"""


class TaskBusy(AgentError):
    """Another worker has the lock."""


class TaskLost(AgentError):
    """Another worker may have this task now, so this one must not write anything else."""


class Lock:
    def __init__(self, client: redis.Redis, task_key: str, seconds: float) -> None:
        self.client = client
        self.task_key = task_key
        self.key = f"platform:lock:{task_key}"
        self.milliseconds = int(seconds * 1000)
        # Only who knows it can renew or release the lock.
        self.token = secrets.token_hex(16)

    def acquire(self) -> bool:
        return self._run(_ACQUIRE, self.milliseconds)

    def renew(self) -> bool:
        """Whether the lock is still ours. If it is, its time starts again."""
        return self._run(_RENEW, self.milliseconds)

    def release(self) -> None:
        self._run(_RELEASE)

    def is_held(self) -> bool:
        """Whether anybody has it."""
        with _explained():
            return bool(self.client.exists(self.key))

    def check(self) -> None:
        """Before each write. It also renews the lock, so the write has all the time of the lock to finish."""
        if not self.renew():
            raise TaskLost(f"the lock of the task {self.task_key} was lost, so nothing else was written")

    def _run(self, script: str, *arguments: int) -> bool:
        with _explained():
            return bool(self.client.eval(script, 1, self.key, self.token, *arguments))


class Locks:
    def __init__(
        self, client: redis.Redis, *, seconds: float = LOCK_SECONDS, renew_every: float = RENEW_SECONDS
    ) -> None:
        self.client = client
        self.seconds = seconds
        self.renew_every = renew_every

    @contextmanager
    def hold(self, task_key: str) -> Iterator[Lock]:
        """Lock the task and keep the lock alive. Raises `TaskBusy` without waiting."""
        lock = Lock(self.client, task_key, self.seconds)
        if not lock.acquire():
            raise TaskBusy(
                f"another run is working on the task {task_key}. If it was killed, its lock ends in up to "
                f"{self.seconds:g} seconds"
            )
        stop = threading.Event()
        thread = threading.Thread(target=self._keep, args=(lock, stop), daemon=True)
        thread.start()
        try:
            yield lock
        finally:
            stop.set()
            thread.join()
            try:
                lock.release()
            except TemporaryError as error:
                # The run already ended, and the lock ends by itself.
                warn(f"the lock of {task_key} was not released: {error}")

    def is_held(self, task_key: str) -> bool:
        return Lock(self.client, task_key, self.seconds).is_held()

    def _keep(self, lock: Lock, stop: threading.Event) -> None:
        while not stop.wait(self.renew_every):
            try:
                if not lock.renew():
                    # `check` will say it before the next write.
                    return
            except TemporaryError:
                # Redis can come back before the lock ends.
                continue


@contextmanager
def open_locks(url: str) -> Iterator[Locks]:
    try:
        client = redis.Redis.from_url(url, socket_timeout=5, socket_connect_timeout=5)
    except ValueError as error:
        raise AgentError(f"the address of Redis is not valid: {error}") from error
    with client:
        yield Locks(client)


@contextmanager
def _explained() -> Iterator[None]:
    try:
        yield
    except redis.RedisError as error:
        raise TemporaryError(f"cannot use the lock in Redis: {error}") from error
