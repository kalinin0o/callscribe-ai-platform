import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import AsyncMock, patch

import pytest

from app.infrastructure.storage import FileStorage
from app.modules.files.repository import FileRepository
from app.infrastructure.excel import parse_excel
from excel_helpers import xlsx

pytestmark = pytest.mark.skipif(os.getenv("CALLSCRIBE_RUN_INTEGRATION") != "1", reason="MongoDB integration is opt-in")
BASE_HEADERS = {"Origin": "http://127.0.0.1:5174", "X-CSRF-Protection": "1"}
SIMPLE = xlsx([["УТ", "Диалог"], ["001", "First"], ["002", "Second"]])


def login(http, email):
    http.cookies.clear()
    data = {"email": email, "password": "Synthetic-password-42"}
    assert http.post("/auth/register", json=data, headers=BASE_HEADERS).status_code == 201
    response = http.post("/auth/login", json=data, headers=BASE_HEADERS)
    assert response.status_code == 200
    return {**BASE_HEADERS, "X-CSRF-Token": response.json()["csrf_token"]}


@pytest.fixture
def files_app(mongo_app):
    http, inspect = mongo_app
    headers = login(http, "excel-owner@example.com")
    workspace = http.post("/workspaces", json={"name": "Files"}, headers=headers).json()["id"]
    return http, inspect, workspace, headers


def upload(http, workspace, headers, content=SIMPLE, name="calls.xlsx"):
    return http.post(f"/workspaces/{workspace}/files", files={"file": (name, content, "application/octet-stream")}, headers=headers)


def assert_clean(http, inspect, workspace):
    assert inspect(lambda db: db.files.count_documents({})) == 0
    assert inspect(lambda db: db.dialogues.count_documents({})) == 0
    assert inspect(lambda db: db.utterances.count_documents({})) == 0
    assert inspect(lambda db: db.workspaces.find_one({"_id": workspace})).get("file_ids", []) == []
    assert not list(http.app.state.settings.storage_root.rglob("*.xlsx"))


def test_upload_download_metadata_pagination_delete(files_app):
    http, inspect, workspace, headers = files_app
    response = upload(http, workspace, headers, name="../../unsafe.xlsx")
    assert response.status_code == 201
    meta = response.json()
    assert meta["name"] == "unsafe.xlsx" and meta["dialogue_count"] == 2
    assert "status" not in meta and "path" not in meta and "_id" not in meta
    base = f'/workspaces/{workspace}/files/{meta["id"]}'
    expected_path = http.app.state.settings.storage_root / workspace / "files" / (meta["id"] + ".xlsx")
    assert expected_path.read_bytes() == SIMPLE
    assert http.get(base).json() == meta
    assert http.get(f"/workspaces/{workspace}/files?limit=1").json()["total"] == 1
    download = http.get(base + "/download")
    assert download.status_code == 200 and download.content == SIMPLE
    assert "attachment" in download.headers["content-disposition"]
    page = http.get(base + "/dialogues?offset=1&limit=1").json()
    assert page["total"] == 2 and len(page["items"]) == 1
    assert page["items"][0]["external_id"] == "002" and "utterances" not in page["items"][0]
    detail = http.get(base + "/dialogues/" + page["items"][0]["id"]).json()
    assert detail["utterances"] == [{"position": 0, "role": None, "text": "Second"}]
    assert http.get(base + "/dialogues?limit=101").status_code == 422
    assert http.get(base + "/dialogues?offset=-1").status_code == 422
    assert http.delete(f"/workspaces/{workspace}", headers=headers).status_code == 409
    assert http.delete(base, headers=headers).status_code == 204
    assert http.get(base).status_code == 404
    assert http.get(base + "/download").status_code == 404
    assert_clean(http, inspect, workspace)
    assert http.delete(f"/workspaces/{workspace}", headers=headers).status_code == 204


def test_grouped_utterance_order_and_pagination(files_app):
    http, _, workspace, headers = files_app
    content = xlsx([["УТ клиента", "Реплика", "Роль"], ["b", "First", "Operator"],
                    ["a", "Other", "Client"], ["b", "Second", "Client"], ["b", "Third", "Operator"]])
    meta = upload(http, workspace, headers, content).json()
    assert meta["format"] == "utterances" and meta["dialogue_count"] == 2 and meta["utterance_count"] == 4
    base = f'/workspaces/{workspace}/files/{meta["id"]}/dialogues'
    summaries = http.get(base).json()["items"]
    assert [item["external_id"] for item in summaries] == ["b", "a"]
    detail = http.get(base + "/" + summaries[0]["id"] + "?offset=1&limit=1").json()
    assert detail["utterance_count"] == 3
    assert detail["utterances"] == [{"position": 1, "role": "Client", "text": "Second"}]
    assert http.get(base + "/missing").status_code == 404


@pytest.mark.parametrize("content,name,status", [(b"", "empty.xlsx", 422), (b"broken", "bad.xlsx", 422),
    (SIMPLE, "old.xls", 422), (SIMPLE, "other.csv", 422),
    (xlsx([["Wrong"], ["Text"]]), "bad.xlsx", 422), (xlsx([["УТ", "Диалог"]]), "empty.xlsx", 422)])
def test_invalid_imports_leave_no_partial_data(files_app, content, name, status):
    http, inspect, workspace, headers = files_app
    assert upload(http, workspace, headers, content, name).status_code == status
    assert_clean(http, inspect, workspace)


def test_size_and_row_limits_rollback(files_app):
    http, inspect, workspace, headers = files_app
    http.app.state.settings.max_upload_bytes = 100
    assert upload(http, workspace, headers).status_code == 413
    assert_clean(http, inspect, workspace)
    http.app.state.settings.max_upload_bytes = 10485760
    http.app.state.settings.max_excel_rows = 1
    assert upload(http, workspace, headers).status_code == 422
    assert_clean(http, inspect, workspace)


@pytest.mark.parametrize("stage", ["open", "begin", "children", "publish"])
def test_failure_compensates_files_metadata_and_children(files_app, stage):
    http, inspect, workspace, headers = files_app
    async def fail_after_children(self, file_id, parsed):
        await original_children(self, file_id, parsed)
        raise RuntimeError("synthetic persistence failure")
    async def fail_after_begin(self, document):
        await original_begin(self, document)
        raise RuntimeError("synthetic metadata failure")
    original_children = FileRepository.save_dialogues
    original_begin = FileRepository.begin
    patches = {
        "open": patch.object(FileStorage, "open_new", side_effect=OSError("synthetic disk failure")),
        "begin": patch.object(FileRepository, "begin", fail_after_begin),
        "children": patch.object(FileRepository, "save_dialogues", fail_after_children),
        "publish": patch.object(FileRepository, "publish", new=AsyncMock(side_effect=RuntimeError("synthetic publish failure"))),
    }
    with patches[stage], pytest.raises((RuntimeError, OSError)):
        upload(http, workspace, headers)
    assert_clean(http, inspect, workspace)


def test_parallel_uploads_have_independent_files_and_dialogues(files_app):
    http, inspect, workspace, headers = files_app
    def send(index):
        return upload(http, workspace, headers, xlsx([["УТ", "Диалог"], [index, f"Text {index}"]]))
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(executor.map(send, [1, 2]))
    assert [response.status_code for response in responses] == [201, 201]
    assert responses[0].json()["id"] != responses[1].json()["id"]
    assert len(list(http.app.state.settings.storage_root.rglob("*.xlsx"))) == 2
    assert inspect(lambda db: db.files.count_documents({"status": "ready"})) == 2
    for response in responses:
        base = f'/workspaces/{workspace}/files/{response.json()["id"]}'
        summaries = http.get(base + "/dialogues").json()["items"]
        assert len(summaries) == 1
        assert http.get(base + "/dialogues/" + summaries[0]["id"]).status_code == 200


def test_workspace_cannot_be_deleted_during_upload(files_app):
    http, _, workspace, headers = files_app
    entered, release = Event(), Event()
    def waiting_parser(*args):
        entered.set()
        assert release.wait(5)
        return parse_excel(*args)
    with patch("app.modules.files.service.parse_excel", waiting_parser), ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(upload, http, workspace, headers)
        try:
            assert entered.wait(5)
            assert http.delete(f"/workspaces/{workspace}", headers=headers).status_code == 409
        finally:
            release.set()
        assert future.result(timeout=5).status_code == 201


def test_resource_isolation_and_csrf(files_app):
    http, _, workspace, headers = files_app
    meta = upload(http, workspace, headers).json()
    base = f'/workspaces/{workspace}/files/{meta["id"]}'
    dialogue_id = http.get(base + "/dialogues").json()["items"][0]["id"]
    second = http.post("/workspaces", json={"name": "Second"}, headers=headers).json()["id"]
    assert http.get(f'/workspaces/{second}/files/{meta["id"]}').status_code == 404
    second_file = upload(http, second, headers).json()["id"]
    assert http.get(f'/workspaces/{second}/files/{second_file}/dialogues/{dialogue_id}').status_code == 404
    assert upload(http, workspace, {**headers, "X-CSRF-Token": "wrong"}).status_code == 403
    assert http.delete(base, headers={**headers, "X-CSRF-Token": "wrong"}).status_code == 403
    foreign = login(http, "excel-other@example.com")
    for suffix in ("", "/download", "/dialogues", "/dialogues/" + dialogue_id):
        assert http.get(base + suffix).status_code == 404
    assert http.get(f"/workspaces/{workspace}/files").status_code == 404
    assert upload(http, workspace, foreign).status_code == 404
    assert http.delete(base, headers=foreign).status_code == 404
    http.cookies.clear()
    assert http.get(base).status_code == 401
    assert upload(http, workspace, BASE_HEADERS).status_code == 401
    assert http.delete(base, headers=BASE_HEADERS).status_code == 401
