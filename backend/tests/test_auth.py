from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError

from app.config import Settings
from app.main import create_app
from app.modules.auth.dependencies import get_auth_service, get_current_user
from app.modules.auth.schemas import UserResponse
from app.modules.auth.service import AuthService, hasher, hash_session_token

ORIGIN = "http://127.0.0.1:5174"
HEADERS = {"Origin": ORIGIN, "X-CSRF-Protection": "1"}
ACCOUNT = {"email": "synthetic@example.com", "password": "Synthetic-password-42"}


class MemoryRepository:
    def __init__(self):
        self.users = {}
        self.sessions = {}

    async def create_user(self, user):
        if any(existing["email"] == user["email"] for existing in self.users.values()):
            raise DuplicateKeyError("duplicate")
        self.users[user["_id"]] = deepcopy(user)

    async def get_user_by_email(self, email):
        return next((user for user in self.users.values() if user["email"] == email), None)

    async def get_user(self, user_id):
        return self.users.get(user_id)

    async def update_password_hash(self, user_id, value):
        self.users[user_id]["password_hash"] = value

    async def create_session(self, session):
        self.sessions[session["_id"]] = deepcopy(session)

    async def get_active_session(self, token_hash, now):
        session = self.sessions.get(token_hash)
        return session if session and session["expires_at"] > now else None

    async def revoke_session(self, token_hash):
        self.sessions.pop(token_hash, None)


@pytest.fixture
def auth():
    config = Settings(_env_file=None)
    repository = MemoryRepository()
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
    app = create_app(config)
    app.dependency_overrides[get_auth_service] = lambda: AuthService(repository, config)

    @app.get("/private", response_model=UserResponse)
    async def private(user: UserResponse = Depends(get_current_user)):
        return user

    @app.post("/private", response_model=UserResponse)
    async def private_mutation(user: UserResponse = Depends(get_current_user)):
        return user

    with patch("app.main.AsyncMongoClient") as factory:
        factory.return_value.__getitem__.return_value = database
        factory.return_value.close = AsyncMock()
        with TestClient(app) as http:
            yield http, repository


def login(http):
    assert http.post("/auth/register", json=ACCOUNT, headers=HEADERS).status_code == 201
    response = http.post("/auth/login", json=ACCOUNT, headers=HEADERS)
    assert response.status_code == 200
    return response


def test_registration_and_duplicate_email(auth):
    http, repository = auth
    response = http.post("/auth/register", json=ACCOUNT, headers=HEADERS)
    assert response.status_code == 201
    assert set(response.json()) == {"id", "email", "created_at"}
    user = next(iter(repository.users.values()))
    assert user["password_hash"].startswith("$argon2id$")
    assert hasher.verify(user["password_hash"], ACCOUNT["password"])
    assert ACCOUNT["password"] not in response.text
    assert "password_hash" not in response.text
    duplicate = http.post("/auth/register", json={**ACCOUNT, "email": "SYNTHETIC@EXAMPLE.COM"}, headers=HEADERS)
    assert duplicate.status_code == 409
    assert len(repository.users) == 1


def test_login_cookie_me_and_dependency(auth):
    http, repository = auth
    response = login(http)
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert "Max-Age=86400" in cookie and "Path=/" in cookie
    token = http.cookies.get("callscribe_session")
    assert token not in response.text
    assert token not in repository.sessions
    assert hash_session_token(token) in repository.sessions
    assert response.headers["cache-control"] == "no-store"
    assert set(response.json()) == {"user", "csrf_token"}
    assert http.get("/auth/me").json() == response.json()
    assert http.get("/private").json() == response.json()["user"]
    assert "password" not in http.get("/auth/me").text


def test_wrong_password_and_unknown_email_are_indistinguishable(auth):
    http, _ = auth
    login(http)
    wrong = http.post("/auth/login", json={**ACCOUNT, "password": "Wrong-password-42"}, headers=HEADERS)
    unknown = http.post("/auth/login", json={**ACCOUNT, "email": "unknown@example.com"}, headers=HEADERS)
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json() == {"detail": "Неверный email или пароль"}
    assert "password_hash" not in wrong.text


@pytest.mark.parametrize("token", [None, "invalid", "x" * 43])
def test_anonymous_or_invalid_session(auth, token):
    http, _ = auth
    if token:
        http.cookies.set("callscribe_session", token)
    assert http.get("/auth/me").status_code == 401
    assert http.get("/private").status_code == 401


def test_logout_revokes_stolen_cookie(auth):
    http, repository = auth
    response = login(http)
    old_token = http.cookies.get("callscribe_session")
    logout = http.post("/auth/logout", headers={**HEADERS, "X-CSRF-Token": response.json()["csrf_token"]})
    assert logout.status_code == 204 and logout.content == b""
    assert "Max-Age=0" in logout.headers["set-cookie"]
    assert not repository.sessions
    assert http.get("/auth/me").status_code == 401
    http.cookies.set("callscribe_session", old_token)
    assert http.get("/auth/me").status_code == 401


def test_expiry_does_not_wait_for_ttl_cleanup(auth):
    http, repository = auth
    login(http)
    session = next(iter(repository.sessions.values()))
    session["expires_at"] = datetime.now(UTC) - timedelta(seconds=1)
    assert repository.sessions  # Document still exists, but must no longer authorize access.
    assert http.get("/auth/me").status_code == 401


def test_login_rotates_and_revokes_previous_session(auth):
    http, repository = auth
    first = login(http)
    old_token = http.cookies.get("callscribe_session")
    second = http.post("/auth/login", json=ACCOUNT, headers=HEADERS)
    assert second.status_code == 200
    assert old_token != http.cookies.get("callscribe_session")
    assert first.json()["csrf_token"] != second.json()["csrf_token"]
    assert hash_session_token(old_token) not in repository.sessions
    http.cookies.clear()
    http.cookies.set("callscribe_session", old_token)
    assert http.get("/auth/me").status_code == 401


@pytest.mark.parametrize("headers", [
    {}, {"Origin": ORIGIN}, {"X-CSRF-Protection": "1"},
    {**HEADERS, "Origin": "null"}, {**HEADERS, "Origin": "https://attacker.example"},
    {**HEADERS, "Origin": ORIGIN + ".attacker.example"},
    {**HEADERS, "Sec-Fetch-Site": "cross-site"},
])
@pytest.mark.parametrize("path", ["/auth/register", "/auth/login", "/auth/logout"])
def test_csrf_origin_and_custom_header_required(auth, headers, path):
    http, repository = auth
    response = http.post(path, json=ACCOUNT, headers=headers)
    assert response.status_code == 403
    assert not repository.users and not repository.sessions


def test_session_csrf_required_for_logout_and_protected_mutations(auth):
    http, _ = auth
    response = login(http)
    for path in ("/auth/logout", "/private"):
        assert http.post(path, headers=HEADERS).status_code == 403
        assert http.post(path, headers={**HEADERS, "X-CSRF-Token": "wrong"}).status_code == 403
    assert http.get("/auth/me").status_code == 200
    headers = {**HEADERS, "X-CSRF-Token": response.json()["csrf_token"]}
    assert http.post("/private", headers=headers).status_code == 200
    assert http.post("/auth/logout", headers=headers).status_code == 204


def test_csrf_token_is_bound_to_its_session(auth):
    http, _ = auth
    first = login(http)
    second = http.post("/auth/login", json=ACCOUNT, headers=HEADERS)
    assert second.status_code == 200
    assert http.post("/auth/logout", headers={**HEADERS, "X-CSRF-Token": first.json()["csrf_token"]}).status_code == 403
    assert http.get("/auth/me").status_code == 200


def test_registration_requires_json(auth):
    http, _ = auth
    assert http.post("/auth/register", data=ACCOUNT, headers=HEADERS).status_code == 415


@pytest.mark.parametrize("payload", [
    {**ACCOUNT, "password": "tiny42"}, {**ACCOUNT, "email": "invalid"},
    {**ACCOUNT, "password": "x" * 129}, {**ACCOUNT, "admin": True},
])
def test_validation_never_echoes_password(auth, payload):
    http, _ = auth
    response = http.post("/auth/register", json=payload, headers=HEADERS)
    assert response.status_code == 422
    assert payload["password"] not in response.text
    assert '"input"' not in response.text


def test_configurable_secure_cookie(auth):
    http, _ = auth
    http.app.state.settings.session_cookie_secure = True
    http.app.state.settings.session_cookie_samesite = "strict"
    response = login(http)
    assert "Secure" in response.headers["set-cookie"]
    assert "SameSite=strict" in response.headers["set-cookie"]


def test_insecure_samesite_none_is_rejected():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, session_cookie_samesite="none", session_cookie_secure=False)


@pytest.mark.parametrize("origin", ["*", "null", "https://example.com/", "https://example.com/path"])
def test_invalid_origin_config_rejected(origin):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, csrf_allowed_origins=[origin])
