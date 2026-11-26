from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from pymongo.errors import ServerSelectionTimeoutError
import pytest

from app.config import Settings
from app.main import create_app


@pytest.fixture
def mongo():
    database = SimpleNamespace(
        command=AsyncMock(return_value={"ok": 1}),
        workspaces=SimpleNamespace(create_index=AsyncMock()),
        knowledge_bases=SimpleNamespace(create_index=AsyncMock()),
        knowledge_documents=SimpleNamespace(create_index=AsyncMock()),
        transcriptions=SimpleNamespace(create_index=AsyncMock()),
        analysis_results=SimpleNamespace(create_index=AsyncMock()),
        analyses=SimpleNamespace(create_index=AsyncMock()),
        files=SimpleNamespace(create_index=AsyncMock()),
        dialogues=SimpleNamespace(create_index=AsyncMock()),
        utterances=SimpleNamespace(create_index=AsyncMock()),
        users=SimpleNamespace(create_index=AsyncMock()),
        sessions=SimpleNamespace(create_index=AsyncMock()),
    )
    with patch("app.main.AsyncMongoClient") as factory:
        client = factory.return_value
        client.__getitem__.return_value = database
        client.close = AsyncMock()
        yield database, client


def test_health_checks_database_and_closes_client(mongo):
    database, client = mongo
    with TestClient(create_app(Settings(_env_file=None))) as http:
        response = http.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "database": "ok"}
        assert database.command.await_count == 2
    client.close.assert_awaited_once()


def test_health_reports_database_failure(mongo):
    database, _ = mongo
    with TestClient(create_app(Settings(_env_file=None))) as http:
        database.command.side_effect = ServerSelectionTimeoutError("unavailable")
        response = http.get("/health")
        assert response.status_code == 503
        assert response.json() == {"status": "error", "database": "unavailable"}


def test_startup_failure_closes_client(mongo):
    database, client = mongo
    database.command.side_effect = ServerSelectionTimeoutError("unavailable")
    with pytest.raises(ServerSelectionTimeoutError):
        with TestClient(create_app(Settings(_env_file=None))):
            pass
    client.close.assert_awaited_once()
