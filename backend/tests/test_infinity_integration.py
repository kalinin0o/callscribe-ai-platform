import os

import pytest

from excel_helpers import xlsx

pytestmark = pytest.mark.skipif(os.getenv("CALLSCRIBE_RUN_INTEGRATION") != "1", reason="MongoDB integration is opt-in")
HEADERS = {"Origin": "http://127.0.0.1:5174", "X-CSRF-Protection": "1"}


def sign_in(http, email):
    http.cookies.clear()
    account = {"email": email, "password": "Synthetic-password-42"}
    assert http.post("/auth/register", json=account, headers=HEADERS).status_code == 201
    session = http.post("/auth/login", json=account, headers=HEADERS).json()
    return {**HEADERS, "X-CSRF-Token": session["csrf_token"]}


def test_infinity_persistence_preview_metadata_and_isolation(mongo_app):
    http, inspect = mongo_app
    headers = sign_in(http, "infinity-owner@example.com")
    workspace = http.post("/workspaces", json={"name": "Infinity"}, headers=headers).json()["id"]
    source = xlsx([["id_infinity_connection", "role_name", "text", "begin_time", "УТ Головного клиента", "duration", "info_event"],
        ["call-a", "Operator", "Late", 2, "same-client", 1.5, "late-event"],
        ["call-b", "Client", "Different call", 1, "same-client", 2, "other-event"],
        ["call-a", "Client", "Early", 1, "same-client", 0.5, "early-event"]])
    response = http.post(f"/workspaces/{workspace}/files", files={"file": ("infinity.xlsx", source)}, headers=headers)
    assert response.status_code == 201
    meta = response.json()
    assert meta["format"] == "infinity" and meta["dialogue_count"] == 2 and meta["utterance_count"] == 3
    base = f'/workspaces/{workspace}/files/{meta["id"]}'
    dialogues = http.get(base + "/dialogues").json()["items"]
    assert [dialogue["external_id"] for dialogue in dialogues] == ["call-a", "call-b"]
    detail_path = base + "/dialogues/" + dialogues[0]["id"]
    detail = http.get(detail_path).json()
    assert detail["metadata"] == {"id_infinity_connection": "call-a"}
    assert [line["text"] for line in detail["utterances"]] == ["Early", "Late"]
    assert detail["utterances"][0]["metadata"]["duration"] == 0.5
    assert detail["utterances"][0]["metadata"]["info_event"] == "early-event"
    assert http.get(detail_path + "?offset=1&limit=1").json()["utterances"][0]["text"] == "Late"
    stored = inspect(lambda db: db.utterances.find_one({"file_id": meta["id"], "text": "Late"}))
    assert stored["metadata"]["УТ Головного клиента"] == "same-client"
    assert stored["role"] == "Operator" and stored["metadata"]["begin_time"] == 2
    foreign = sign_in(http, "infinity-other@example.com")
    for path in (base, base + "/dialogues", detail_path, base + "/download"):
        assert http.get(path).status_code == 404
    assert http.delete(base, headers=foreign).status_code == 404


def test_ambiguous_and_invalid_infinity_imports_rollback(mongo_app):
    http, inspect = mongo_app
    headers = sign_in(http, "infinity-errors@example.com")
    workspace = http.post("/workspaces", json={"name": "Validation"}, headers=headers).json()["id"]
    cases = [
        [["УТ", "Диалог", "id_infinity_connection", "role_name", "text", "begin_time"], ["a", "dialogue", "b", "Client", "Text", 1]],
        [["id_infinity_connection", "role_name", "text", "begin_time"], ["a", 123, "Text", 1]],
        [["id_infinity_connection", "role_name", "text", "begin_time"], ["a", "Client", None, 1]],
    ]
    for rows in cases:
        response = http.post(f"/workspaces/{workspace}/files", files={"file": ("invalid.xlsx", xlsx(rows))}, headers=headers)
        assert response.status_code == 422
        assert inspect(lambda db: db.files.count_documents({})) == 0
        assert inspect(lambda db: db.dialogues.count_documents({})) == 0
        assert inspect(lambda db: db.utterances.count_documents({})) == 0
        assert inspect(lambda db: db.workspaces.find_one({"_id": workspace})).get("file_ids", []) == []
        assert not list(http.app.state.settings.storage_root.rglob("*.xlsx"))
