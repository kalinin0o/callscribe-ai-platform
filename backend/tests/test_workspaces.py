from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service
from app.modules.auth.service import AuthService, hash_session_token
from app.modules.workspaces.repository import WorkspaceRepository
from app.modules.workspaces.router import get_workspace_service
from app.modules.workspaces.service import WorkspaceService

HEADERS = {"Origin": "http://127.0.0.1:5174", "X-CSRF-Protection": "1", "X-CSRF-Token": "csrf"}
TOKEN = "x" * 43


@pytest.fixture
def workspace_app():
    config = Settings(_env_file=None)
    now = datetime.now(UTC)
    user = {"_id": "owner", "email": "synthetic@example.com", "created_at": now}
    session = {"_id": hash_session_token(TOKEN), "user_id": "owner", "csrf_token": "csrf", "expires_at": now + timedelta(hours=1)}
    auth_repo = SimpleNamespace(
        get_user=AsyncMock(return_value=user),
        get_active_session=AsyncMock(side_effect=lambda value, _: session if value == session["_id"] else None),
    )
    document = {"_id": "workspace", "owner_id": "owner", "name": "Example", "created_at": now, "updated_at": now, "internal": "private"}
    repo = AsyncMock(spec=WorkspaceRepository)
    repo.create.side_effect = lambda doc: doc
    repo.list_owned.return_value = [document]
    repo.get_owned.return_value = document
    repo.rename_owned.side_effect = lambda _, owner, name, updated: {**document, "name": name, "updated_at": updated}
    repo.delete_owned.return_value = True
    database = SimpleNamespace(
        command=AsyncMock(return_value={"ok": 1}),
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
        workspaces=SimpleNamespace(create_index=AsyncMock()),
    )
    app = create_app(config)
    app.dependency_overrides[get_auth_service] = lambda: AuthService(auth_repo, config)
    app.dependency_overrides[get_workspace_service] = lambda: WorkspaceService(repo)
    with patch("app.main.AsyncMongoClient") as factory:
        factory.return_value.__getitem__.return_value = database
        factory.return_value.close = AsyncMock()
        with TestClient(app) as http:
            http.cookies.set(config.session_cookie_name, TOKEN)
            yield http, repo


def test_owner_crud_and_public_fields(workspace_app):
    http, repo = workspace_app
    response = http.post("/workspaces", json={"name": "  Sales  "}, headers=HEADERS)
    assert response.status_code == 201
    created = response.json()
    assert created["name"] == "Sales" and created["created_at"] == created["updated_at"]
    assert set(created) == {"id", "name", "created_at", "updated_at"}
    assert repo.create.call_args.args[0]["owner_id"] == "owner"
    assert http.get("/workspaces").status_code == 200
    repo.list_owned.assert_awaited_once_with("owner")
    response = http.get("/workspaces/workspace")
    assert response.status_code == 200
    assert set(response.json()) == set(created)
    assert response.headers["cache-control"] == "no-store"
    repo.get_owned.assert_awaited_once_with("workspace", "owner")
    response = http.patch("/workspaces/workspace", json={"name": "Renamed"}, headers=HEADERS)
    assert response.status_code == 200 and response.json()["name"] == "Renamed"
    assert repo.rename_owned.call_args.args[:3] == ("workspace", "owner", "Renamed")
    assert http.delete("/workspaces/workspace", headers=HEADERS).status_code == 204
    repo.delete_owned.assert_awaited_once_with("workspace", "owner")


@pytest.mark.parametrize("method,path", [
    ("GET", "/workspaces"), ("GET", "/workspaces/workspace"),
    ("POST", "/workspaces"), ("PATCH", "/workspaces/workspace"), ("DELETE", "/workspaces/workspace"),
])
def test_anonymous_access_denied(workspace_app, method, path):
    http, repo = workspace_app
    http.cookies.clear()
    options = {"json": {"name": "Example"}} if method in {"POST", "PATCH"} else {}
    assert http.request(method, path, headers=HEADERS, **options).status_code == 401
    assert not repo.mock_calls


@pytest.mark.parametrize("payload", [
    {"name": ""}, {"name": " \t\n"}, {"name": "x" * 121}, {"name": None},
    {"name": 42}, {}, {"name": "Example", "owner_id": "attacker"},
    {"name": "Example", "created_at": "2020-01-01"},
])
@pytest.mark.parametrize("method,path", [("POST", "/workspaces"), ("PATCH", "/workspaces/workspace")])
def test_invalid_names_and_injected_fields(workspace_app, payload, method, path):
    http, repo = workspace_app
    assert http.request(method, path, json=payload, headers=HEADERS).status_code == 422
    assert not repo.mock_calls


def test_maximum_trimmed_name_is_valid(workspace_app):
    http, _ = workspace_app
    response = http.post("/workspaces", json={"name": "  " + "x" * 120 + "  "}, headers=HEADERS)
    assert response.status_code == 201 and len(response.json()["name"]) == 120


@pytest.mark.parametrize("method", ["GET", "PATCH", "DELETE"])
def test_missing_workspace_is_404(workspace_app, method):
    http, repo = workspace_app
    repo.get_owned.return_value = None
    repo.rename_owned.side_effect = None
    repo.rename_owned.return_value = None
    repo.delete_owned.return_value = False
    options = {"json": {"name": "Example"}} if method == "PATCH" else {}
    response = http.request(method, "/workspaces/nonexistent", headers=HEADERS, **options)
    assert response.status_code == 404
    assert response.json() == {"detail": "Рабочее пространство не найдено"}


@pytest.mark.parametrize("method,path", [
    ("POST", "/workspaces"), ("PATCH", "/workspaces/workspace"), ("DELETE", "/workspaces/workspace"),
])
@pytest.mark.parametrize("change", [
    {"X-CSRF-Token": ""}, {"X-CSRF-Token": "wrong"}, {"Origin": "https://attacker.example"},
    {"Origin": "null"}, {"X-CSRF-Protection": ""},
])
def test_workspace_mutations_require_csrf(workspace_app, method, path, change):
    http, repo = workspace_app
    options = {"json": {"name": "Example"}} if method != "DELETE" else {}
    assert http.request(method, path, headers={**HEADERS, **change}, **options).status_code == 403
    assert not repo.mock_calls
