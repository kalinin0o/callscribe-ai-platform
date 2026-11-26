"""Localhost Docker/Nginx CRUD smoke test. Cleans only its unique synthetic account."""
import asyncio
import json
import secrets
import sys
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pymongo import AsyncMongoClient
from app.config import Settings

BASE = "http://127.0.0.1:5174"
settings = Settings()
email = f"workspace-smoke-{uuid4().hex}@example.com"
account = {"email": email, "password": secrets.token_urlsafe(24)}
http = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
csrf = None


def request(path, method="GET", data=None, headers=None):
    supplied = {}
    if method != "GET":
        supplied.update({"Origin": BASE, "X-CSRF-Protection": "1", "Content-Type": "application/json"})
        if csrf:
            supplied["X-CSRF-Token"] = csrf
    supplied.update(headers or {})
    req = Request(BASE + "/api" + path, method=method, headers=supplied,
                  data=None if data is None else json.dumps(data).encode("utf-8"))
    try:
        response = http.open(req, timeout=10)
    except HTTPError as error:
        response = error
    with response:
        raw = response.read().decode("utf-8")
        assert "password_hash" not in raw and "$argon2" not in raw
        return response.status, json.loads(raw) if raw else None


async def cleanup():
    assert email.startswith("workspace-smoke-") and email.endswith("@example.com")
    async with AsyncMongoClient(settings.mongodb_uri.get_secret_value()) as client:
        db = client[settings.mongodb_database]
        user = await db.users.find_one({"email": email})
        if user:
            await db.workspaces.delete_many({"owner_id": user["_id"]})
            await db.sessions.delete_many({"user_id": user["_id"]})
            await db.users.delete_one({"_id": user["_id"], "email": email})


try:
    assert request("/workspaces")[0] == 401
    assert request("/auth/register", "POST", account)[0] == 201
    print("Registration: 201")
    status, session = request("/auth/login", "POST", account)
    assert status == 200
    csrf = session["csrf_token"]
    print("Login: 200")
    assert request("/workspaces") == (200, [])
    assert request("/workspaces", "POST", {"name": "Blocked"}, {"X-CSRF-Token": "wrong"})[0] == 403
    status, created = request("/workspaces", "POST", {"name": "Synthetic workspace"})
    assert status == 201 and set(created) == {"id", "name", "created_at", "updated_at"}
    path = "/workspaces/" + created["id"]
    print("Create: 201")
    assert request("/workspaces") == (200, [created])
    assert request(path) == (200, created)
    print("List / detail: 200; dates match persisted data")
    status, updated = request(path, "PATCH", {"name": "Renamed workspace"})
    assert status == 200 and updated["name"] == "Renamed workspace"
    assert updated["created_at"] == created["created_at"]
    assert updated["updated_at"] >= created["updated_at"]
    assert request(path) == (200, updated)
    print("Rename: 200")
    assert request(path, "DELETE")[0] == 204
    assert request(path)[0] == 404
    assert request("/workspaces") == (200, [])
    print("Delete: 204; deleted workspace: 404; list empty")
    assert request("/auth/logout", "POST", {})[0] == 204
    assert request("/workspaces")[0] == 401
    print("Logout: 204; anonymous list: 401")
finally:
    asyncio.run(cleanup())
    print("Only the synthetic account and its test resources cleaned up")
