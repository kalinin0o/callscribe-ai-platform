import os
from datetime import datetime, timedelta

import pytest

pytestmark = pytest.mark.skipif(os.getenv("CALLSCRIBE_RUN_INTEGRATION") != "1", reason="MongoDB integration is opt-in")
HEADERS = {"Origin": "http://127.0.0.1:5174", "X-CSRF-Protection": "1"}


def sign_in(http, email):
    data = {"email": email, "password": "Synthetic-password-42"}
    http.cookies.clear()
    assert http.post("/auth/register", json=data, headers=HEADERS).status_code == 201
    response = http.post("/auth/login", json=data, headers=HEADERS)
    assert response.status_code == 200
    return {**HEADERS, "X-CSRF-Token": response.json()["csrf_token"]}, response.json()["user"]["id"]


def test_real_mongo_owned_crud_and_isolation(mongo_app):
    http, inspect = mongo_app
    owner_headers, owner_id = sign_in(http, "workspace-owner@example.com")
    owner_cookie = http.cookies.get("callscribe_session")
    before = datetime.now().astimezone()
    created = http.post("/workspaces", json={"name": "  Owner space  "}, headers=owner_headers)
    assert created.status_code == 201
    item = created.json()
    path = "/workspaces/" + item["id"]
    assert item["name"] == "Owner space"
    assert set(item) == {"id", "name", "created_at", "updated_at"}
    assert item["created_at"] == item["updated_at"]
    assert before - timedelta(milliseconds=1) <= datetime.fromisoformat(item["created_at"]) <= datetime.now().astimezone()
    document = inspect(lambda db: db.workspaces.find_one({"_id": item["id"]}))
    assert document["owner_id"] == owner_id
    indexes = inspect(lambda db: db.workspaces.index_information())
    assert indexes["workspaces_owner_created"]["key"][0] == ("owner_id", 1)
    assert http.get("/workspaces").json() == [item]
    assert http.get(path).json() == item

    foreign_headers, _ = sign_in(http, "workspace-other@example.com")
    other = http.post("/workspaces", json={"name": "Other space"}, headers=foreign_headers)
    assert other.status_code == 201
    assert http.get("/workspaces").json() == [other.json()]
    for method in ("GET", "PATCH", "DELETE"):
        options = {"json": {"name": "Stolen"}} if method == "PATCH" else {}
        denied = http.request(method, path, headers=foreign_headers, **options)
        missing = http.request(method, "/workspaces/missing", headers=foreign_headers, **options)
        assert denied.status_code == missing.status_code == 404
        assert denied.json() == missing.json()
    assert inspect(lambda db: db.workspaces.find_one({"_id": item["id"]}))["name"] == "Owner space"

    http.cookies.clear()
    http.cookies.set("callscribe_session", owner_cookie)
    renamed = http.patch(path, json={"name": "Renamed"}, headers=owner_headers)
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Renamed"
    assert renamed.json()["created_at"] == item["created_at"]
    assert datetime.fromisoformat(renamed.json()["updated_at"]) > datetime.fromisoformat(item["updated_at"])
    assert http.delete(path, headers=owner_headers).status_code == 204
    assert http.get(path).status_code == 404
    assert http.delete(path, headers=owner_headers).status_code == 404
    assert http.get("/workspaces").json() == []
    assert inspect(lambda db: db.workspaces.count_documents({})) == 1
    assert inspect(lambda db: db.workspaces.find_one({"_id": other.json()["id"]})) is not None
    assert inspect(lambda db: db.users.count_documents({})) == 2
    assert inspect(lambda db: db.sessions.count_documents({})) == 2
