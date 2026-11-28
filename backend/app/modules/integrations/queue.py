"""Redis plumbing for background work: a job stream and per-connection locks.

Why Redis *Streams* (and not a plain list)? A stream with a consumer group
gives at-least-once delivery: a message stays "pending" until the worker
acknowledges it (XACK). If a worker dies mid-job, another worker reclaims the
message (XAUTOCLAIM) after it has been idle for a while.

The stream only says "work item X of organization Y is ready". The real job
state (status, attempts, counters) lives in PostgreSQL, so a duplicated or
replayed message is harmless: the worker re-checks the job in the database,
under Row-Level Security for that organization, before doing anything.
"""

import json
import logging
import uuid
from dataclasses import dataclass
from enum import StrEnum

from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError

logger = logging.getLogger(__name__)

STREAM = "revnex:integrations:work"
GROUP = "revnex-integration-workers"
STREAM_MAX_LENGTH = 100_000
_LOCK_PREFIX = "revnex:integrations:lock:connection:"

# Delete the lock only if we still own it (another worker may have taken it
# after our lease expired).
_RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) end
return 0
"""
_EXTEND = """
if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('pexpire', KEYS[1], ARGV[2]) end
return 0
"""


class WorkKind(StrEnum):
    SYNC_JOB = "sync_job"
    WEBHOOK_EVENT = "webhook_event"


@dataclass(frozen=True, slots=True)
class WorkMessage:
    message_id: str
    kind: WorkKind
    organization_id: uuid.UUID
    record_id: uuid.UUID


class MalformedMessageError(ValueError):
    pass


def _parse(message_id: str, fields: dict[str, str]) -> WorkMessage:
    try:
        payload = json.loads(fields["payload"])
        return WorkMessage(
            message_id=message_id,
            kind=WorkKind(payload["kind"]),
            organization_id=uuid.UUID(payload["organization_id"]),
            record_id=uuid.UUID(payload["record_id"]),
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise MalformedMessageError(message_id) from exc


class WorkQueue:
    def __init__(self, redis: Redis) -> None:
        self.redis = redis

    async def ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def publish(
        self, kind: WorkKind, organization_id: uuid.UUID, record_id: uuid.UUID
    ) -> bool:
        """Best effort: False if Redis is unavailable (the sweeper re-publishes)."""
        payload = json.dumps(
            {
                "kind": kind.value,
                "organization_id": str(organization_id),
                "record_id": str(record_id),
            }
        )
        try:
            await self.redis.xadd(
                STREAM, {"payload": payload}, maxlen=STREAM_MAX_LENGTH, approximate=True
            )
        except (RedisError, OSError) as exc:
            logger.warning(
                "Could not publish integration work; it will be retried by the sweeper",
                extra={"error_type": type(exc).__name__},
            )
            return False
        return True

    async def read(self, consumer: str, *, block_ms: int, count: int = 1) -> list[WorkMessage]:
        response = await self.redis.xreadgroup(
            GROUP, consumer, {STREAM: ">"}, count=count, block=block_ms
        )
        return await self._messages(response)

    async def reclaim(
        self, consumer: str, *, min_idle_ms: int, count: int = 10
    ) -> list[WorkMessage]:
        """Take over messages another (probably crashed) worker never acknowledged."""
        result = await self.redis.xautoclaim(
            STREAM, GROUP, consumer, min_idle_time=min_idle_ms, start_id="0-0", count=count
        )
        claimed = result[1] if isinstance(result, list | tuple) and len(result) > 1 else []
        return await self._messages([[STREAM, claimed]])

    async def ack(self, message_id: str) -> None:
        await self.redis.xack(STREAM, GROUP, message_id)
        await self.redis.xdel(STREAM, message_id)

    async def _messages(self, response: object) -> list[WorkMessage]:
        messages: list[WorkMessage] = []
        if not isinstance(response, list):
            return messages
        for _stream, entries in response:
            for message_id, fields in entries or []:
                if not fields:  # deleted entry still listed as pending
                    continue
                try:
                    messages.append(_parse(str(message_id), dict(fields)))
                except MalformedMessageError:
                    # Never processed: acknowledge and drop it, so it cannot loop.
                    logger.warning("Dropping malformed work message", extra={"id": str(message_id)})
                    await self.ack(str(message_id))
        return messages

    # --- per-connection lock ---------------------------------------------------------

    async def acquire_connection_lock(
        self, connection_id: uuid.UUID, owner: str, ttl_ms: int
    ) -> bool:
        acquired = await self.redis.set(f"{_LOCK_PREFIX}{connection_id}", owner, nx=True, px=ttl_ms)
        return bool(acquired)

    async def extend_connection_lock(
        self, connection_id: uuid.UUID, owner: str, ttl_ms: int
    ) -> bool:
        result = await self.redis.eval(
            _EXTEND, 1, f"{_LOCK_PREFIX}{connection_id}", owner, str(ttl_ms)
        )
        return bool(result)

    async def release_connection_lock(self, connection_id: uuid.UUID, owner: str) -> None:
        try:
            await self.redis.eval(_RELEASE, 1, f"{_LOCK_PREFIX}{connection_id}", owner)
        except (RedisError, OSError):
            logger.warning("Could not release connection lock; it will expire")
