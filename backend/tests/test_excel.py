from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

import pytest
from fastapi import FastAPI, File, UploadFile
from fastapi.testclient import TestClient

from app.infrastructure.excel import InvalidExcel, parse_excel
from app.infrastructure.storage import FileStorage
from app.infrastructure.upload_limit import UploadLimitMiddleware
from excel_helpers import xlsx


def parse(tmp_path, content, max_rows=10000, max_unpacked=67108864):
    path = tmp_path / "input.xlsx"
    path.write_bytes(content)
    return parse_excel(path, max_rows, max_unpacked)


def test_complete_dialogues_preserve_text_and_identifiers(tmp_path):
    result = parse(tmp_path, xlsx([["УТ", "Диалог"], ["001", "First\nSecond"], ["001", "Separate dialogue"]]))
    assert result.format == "dialogues" and result.rows == 2
    assert [item.external_id for item in result.dialogues] == ["001", "001"]
    assert [message.model_dump(exclude={"metadata"}) for message in result.dialogues[0].messages] == [{"role": None, "text": "First\nSecond"}]


def test_utterances_group_by_client_in_source_order(tmp_path):
    result = parse(tmp_path, xlsx([["УТ клиента", "Реплика", "Роль"],
        ["b", "First", "Operator"], ["a", "Other", "Client"], ["b", "Second", "Client"], ["b", "Third", "Operator"]]))
    assert [item.external_id for item in result.dialogues] == ["b", "a"]
    assert [line.text for line in result.dialogues[0].messages] == ["First", "Second", "Third"]
    assert [line.role for line in result.dialogues[0].messages] == ["Operator", "Client", "Operator"]


@pytest.mark.parametrize("content", [b"", b"not xlsx", b"PK\x03\x04bad", xlsx([]),
    xlsx([["УТ", "Диалог"]]), xlsx([["Wrong", "Columns"], [1, "text"]]),
    xlsx([["УТ", "Диалог"], [1, None]]), xlsx([["УТ", "Диалог"], [None, "Text"]]),
    xlsx([["УТ", "Диалог", "УТ"], [1, "Text", 1]]),
    xlsx([["УТ", "Диалог"], [1, "=1+1"]]),
    xlsx([["УТ клиента", "Реплика", "Роль"], [1, "Text", " "]]),
])
def test_invalid_excel_rejected(tmp_path, content):
    with pytest.raises(InvalidExcel):
        parse(tmp_path, content)


def test_rows_and_unpacked_limits(tmp_path):
    content = xlsx([["УТ", "Диалог"], [1, "One"], [2, "Two"]])
    assert parse(tmp_path, content, max_rows=2).rows == 2
    with pytest.raises(InvalidExcel, match="строк"):
        parse(tmp_path, content, max_rows=1)
    with pytest.raises(InvalidExcel, match="распакованного"):
        parse(tmp_path, content, max_unpacked=1024)


def test_rejects_zip_bomb_and_macro_disguise(tmp_path):
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("huge.xml", b"0" * 100000)
    with pytest.raises(InvalidExcel, match="распакованного"):
        parse(tmp_path, buffer.getvalue(), max_unpacked=1000)
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        with ZipFile(BytesIO(xlsx([["УТ", "Диалог"], [1, "Text"]]))) as source:
            for entry in source.infolist():
                archive.writestr(entry, source.read(entry.filename))
        archive.writestr("xl/vbaProject.bin", b"macro")
    with pytest.raises(InvalidExcel, match="макрос"):
        parse(tmp_path, buffer.getvalue())


@pytest.mark.parametrize("bad", ["../escape", ".", "", "a/b", "C:\\escape", "x" * 32])
def test_safe_storage_identifiers(tmp_path, bad):
    storage = FileStorage(tmp_path)
    with pytest.raises(ValueError):
        storage.path(bad, uuid4().hex)
    with pytest.raises(ValueError):
        storage.path(uuid4().hex, bad)


def test_unique_storage_paths(tmp_path):
    storage = FileStorage(tmp_path)
    workspace = uuid4().hex
    first, second = uuid4().hex, uuid4().hex
    assert storage.path(workspace, first) != storage.path(workspace, second)
    assert storage.path(workspace, first) == tmp_path / workspace / "files" / f"{first}.xlsx"


def test_body_limit_including_chunked_multipart():
    app = FastAPI()
    app.add_middleware(UploadLimitMiddleware, max_bytes=256)

    @app.post("/workspaces/example/files")
    async def upload(file: UploadFile = File(...)):
        return {"size": len(await file.read())}

    with TestClient(app) as http:
        assert http.post("/workspaces/example/files", files={"file": ("test.xlsx", b"x" * 512)}).status_code == 413
        body = b'--boundary\r\nContent-Disposition: form-data; name="file"; filename="test.xlsx"\r\n\r\n' + b'x' * 512 + b'\r\n--boundary--\r\n'
        response = http.post("/workspaces/example/files", content=iter([body[:100], body[100:]]),
                             headers={"Content-Type": "multipart/form-data; boundary=boundary"})
        assert response.status_code == 413
