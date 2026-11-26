"""Opt in with CALLSCRIBE_RUN_INTEGRATION=1; uses an isolated disposable MongoDB database."""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from app.modules.auth.service import hash_session_token

pytestmark = pytest.mark.skipif(os.getenv("CALLSCRIBE_RUN_INTEGRATION") != "1", reason="MongoDB integration is opt-in")
HEADERS = {"Origin": "http://127.0.0.1:5174", "X-CSRF-Protection": "1"}
ACCOUNT = {"email": "integration@example.com", "password": "Synthetic-password-42"}


def test_real_mongo_lifecycle_indexes_expiry_and_revocation(mongo_app):
    http, inspect = mongo_app
    assert http.get("/auth/me").status_code == 401
    response = http.post("/auth/register", json=ACCOUNT, headers=HEADERS)
    assert response.status_code == 201 and "password_hash" not in response.text
    assert http.post("/auth/register", json=ACCOUNT, headers=HEADERS).status_code == 409
    indexes = inspect(lambda db: db.users.index_information())
    assert indexes["users_email_unique"]["unique"] is True
    indexes = inspect(lambda db: db.sessions.index_information())
    assert indexes["sessions_expiry"]["expireAfterSeconds"] == 0
    http.cookies.clear()
    login = http.post("/auth/login", json=ACCOUNT, headers=HEADERS)
    assert login.status_code == 200
    token = http.cookies.get("callscribe_session")
    session = inspect(lambda db: db.sessions.find_one({"_id": hash_session_token(token)}))
    assert session and session["_id"] != token
    assert http.get("/auth/me").json() == login.json()
    headers = {**HEADERS, "X-CSRF-Token": login.json()["csrf_token"]}
    assert http.post("/auth/logout", headers=headers).status_code == 204
    assert inspect(lambda db: db.sessions.count_documents({})) == 0
    http.cookies.set("callscribe_session", token)
    assert http.get("/auth/me").status_code == 401
    http.cookies.clear()
    login = http.post("/auth/login", json=ACCOUNT, headers=HEADERS)
    assert login.status_code == 200
    token = http.cookies.get("callscribe_session")
    inspect(lambda db: db.sessions.update_one(
        {"_id": hash_session_token(token)},
        {"$set": {"expires_at": datetime.now(UTC) - timedelta(seconds=1)}},
    ))
    assert http.get("/auth/me").status_code == 401


def test_real_mongo_unique_index_resolves_concurrent_registration(mongo_app):
    http, inspect = mongo_app
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(lambda _: http.post("/auth/register", json=ACCOUNT, headers=HEADERS), range(2)))
    assert sorted(response.status_code for response in responses) == [201, 409]
    assert inspect(lambda db: db.users.count_documents({"email": ACCOUNT["email"]})) == 1
