import asyncio
import os

import pytest

from app.core.config import Settings
from app.core.database import Database


@pytest.mark.integration
def test_real_mysql_connection():
    if os.getenv("RAG_RUN_DB_TESTS") != "1":
        pytest.skip("set RAG_RUN_DB_TESTS=1 to run the MySQL integration test")

    async def scenario() -> None:
        database = Database(Settings())
        try:
            await database.ping()
        finally:
            await database.dispose()

    asyncio.run(scenario())
