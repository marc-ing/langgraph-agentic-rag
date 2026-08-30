import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import DomainError
from app.modules.events.models import ChangeEvent, ChangeEventCursor, ChangeEventStatus


class ChangeEventIdConflictError(DomainError):
    code = "CHANGE_EVENT_ID_CONFLICT"


class InvalidChangeEventError(DomainError):
    code = "INVALID_CHANGE_EVENT"


@dataclass(frozen=True)
class ChangeEventResult:
    event: ChangeEvent
    duplicate: bool
    stale: bool


def _required(value: str, *, maximum: int) -> str:
    normalized = value.strip()
    if not normalized or len(normalized) > maximum:
        raise InvalidChangeEventError()
    return normalized


def _payload_digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def record_change_event(
    session: AsyncSession,
    *,
    source: str,
    event_id: str,
    entity_type: str,
    entity_key: str,
    event_type: str,
    sequence_number: int,
    payload: dict[str, Any],
    occurred_at: datetime | None = None,
) -> ChangeEventResult:
    normalized_source = _required(source, maximum=100)
    normalized_event_id = _required(event_id, maximum=128)
    normalized_entity_type = _required(entity_type, maximum=16).upper()
    normalized_entity_key = _required(entity_key, maximum=128)
    normalized_event_type = _required(event_type, maximum=32).upper()
    if sequence_number < 0:
        raise InvalidChangeEventError()
    digest = _payload_digest(payload)
    existing = await session.scalar(
        select(ChangeEvent).where(
            ChangeEvent.source == normalized_source,
            ChangeEvent.event_id == normalized_event_id,
        )
    )
    if existing is not None:
        if (
            existing.payload_sha256 != digest
            or existing.entity_key != normalized_entity_key
            or existing.sequence_number != sequence_number
        ):
            raise ChangeEventIdConflictError()
        return ChangeEventResult(
            event=existing,
            duplicate=True,
            stale=existing.status == ChangeEventStatus.IGNORED.value,
        )

    cursor = await session.scalar(
        select(ChangeEventCursor)
        .where(
            ChangeEventCursor.source == normalized_source,
            ChangeEventCursor.entity_key == normalized_entity_key,
        )
        .with_for_update()
    )
    stale = cursor is not None and sequence_number <= cursor.last_sequence_number
    event = ChangeEvent(
        source=normalized_source,
        event_id=normalized_event_id,
        entity_type=normalized_entity_type,
        entity_key=normalized_entity_key,
        event_type=normalized_event_type,
        sequence_number=sequence_number,
        payload_sha256=digest,
        status=(
            ChangeEventStatus.IGNORED.value
            if stale
            else ChangeEventStatus.RECORDED.value
        ),
        occurred_at=(
            occurred_at.astimezone(UTC).replace(tzinfo=None)
            if occurred_at is not None and occurred_at.tzinfo is not None
            else occurred_at
        ),
    )
    session.add(event)
    now = datetime.now(UTC).replace(tzinfo=None)
    if cursor is None:
        session.add(
            ChangeEventCursor(
                source=normalized_source,
                entity_key=normalized_entity_key,
                last_sequence_number=sequence_number,
                last_event_id=normalized_event_id,
                updated_at=now,
            )
        )
    elif not stale:
        cursor.last_sequence_number = sequence_number
        cursor.last_event_id = normalized_event_id
        cursor.updated_at = now
    await session.flush()
    return ChangeEventResult(event=event, duplicate=False, stale=stale)
