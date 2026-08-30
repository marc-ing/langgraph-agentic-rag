import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.core.config import Settings
from app.core.database import Database
from app.modules.events.models import ChangeEvent, ChangeEventCursor, ChangeEventStatus
from app.modules.events.service import ChangeEventIdConflictError, record_change_event


pytestmark = pytest.mark.integration


def test_change_event_inbox_is_idempotent_and_rejects_stale_sequence():
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run MySQL integration tests")

    async def scenario() -> None:
        database = Database(Settings())
        source = f"drive-{uuid4().hex}"
        entity_key = f"document-{uuid4().hex}"
        try:
            async with database.session() as session:
                recorded = await record_change_event(
                    session,
                    source=source,
                    event_id="evt-2",
                    entity_type="DOCUMENT",
                    entity_key=entity_key,
                    event_type="UPDATE",
                    sequence_number=2,
                    payload={"sha256": "b" * 64},
                )
                assert recorded.event.status == ChangeEventStatus.RECORDED.value
                assert recorded.duplicate is False
                assert recorded.stale is False

            async with database.session() as session:
                duplicate = await record_change_event(
                    session,
                    source=source,
                    event_id="evt-2",
                    entity_type="DOCUMENT",
                    entity_key=entity_key,
                    event_type="UPDATE",
                    sequence_number=2,
                    payload={"sha256": "b" * 64},
                )
                assert duplicate.event.id == recorded.event.id
                assert duplicate.duplicate is True

            async with database.session() as session:
                with pytest.raises(ChangeEventIdConflictError):
                    await record_change_event(
                        session,
                        source=source,
                        event_id="evt-2",
                        entity_type="DOCUMENT",
                        entity_key=entity_key,
                        event_type="UPDATE",
                        sequence_number=2,
                        payload={"sha256": "changed"},
                    )

            async with database.session() as session:
                stale = await record_change_event(
                    session,
                    source=source,
                    event_id="evt-1",
                    entity_type="DOCUMENT",
                    entity_key=entity_key,
                    event_type="MOVE",
                    sequence_number=1,
                    payload={"folder_id": "old"},
                )
                assert stale.event.status == ChangeEventStatus.IGNORED.value
                assert stale.stale is True

            async with database.session() as session:
                latest = await record_change_event(
                    session,
                    source=source,
                    event_id="evt-3",
                    entity_type="DOCUMENT",
                    entity_key=entity_key,
                    event_type="MOVE",
                    sequence_number=3,
                    payload={"folder_id": "new"},
                )
                assert latest.event.status == ChangeEventStatus.RECORDED.value
                cursor = await session.get(ChangeEventCursor, (source, entity_key))
                assert cursor is not None
                assert cursor.last_sequence_number == 3
                assert cursor.last_event_id == "evt-3"
        finally:
            async with database.session() as session:
                await session.execute(
                    delete(ChangeEvent).where(ChangeEvent.source == source)
                )
                await session.execute(
                    delete(ChangeEventCursor).where(
                        ChangeEventCursor.source == source
                    )
                )
            await database.dispose()

    asyncio.run(scenario())
