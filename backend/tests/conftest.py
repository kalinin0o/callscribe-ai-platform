import asyncio
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pymongo import AsyncMongoClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def mongo_app(tmp_path):
    """Only opt-in integration tests request this isolated disposable database."""
    name = "callscribe_test_" + uuid4().hex
    settings = Settings(mongodb_database=name, storage_root=tmp_path / "storage", knowledge_storage_root=tmp_path / "knowledge", transcription_storage_root=tmp_path / "audio")

    async def database_action(action):
        async with AsyncMongoClient(settings.mongodb_uri.get_secret_value(), tz_aware=True) as client:
            return await action(client[name])

    try:
        with TestClient(create_app(settings)) as http:
            yield http, lambda action: asyncio.run(database_action(action))
    finally:
        async def cleanup():
            assert name.startswith("callscribe_test_") and len(name) == len("callscribe_test_") + 32
            async with AsyncMongoClient(settings.mongodb_uri.get_secret_value()) as client:
                database = client[name]
                for collection in ("users", "sessions", "workspaces", "files", "dialogues", "utterances", "analyses", "analysis_results", "knowledge_bases", "knowledge_documents", "transcriptions"):
                    await database[collection].delete_many({})
        asyncio.run(cleanup())
