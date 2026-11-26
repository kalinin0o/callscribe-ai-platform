"""Real Docker/Nginx Excel scenario using synthetic data only."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import secrets
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx2
from pymongo import AsyncMongoClient
from app.config import Settings
from excel_helpers import xlsx

BASE = "http://127.0.0.1:5174"
settings = Settings()
account = {"email": f"excel-smoke-{uuid4().hex}@example.com", "password": secrets.token_urlsafe(24)}
headers = {"Origin": BASE, "X-CSRF-Protection": "1"}
workspace = None


async def cleanup_account():
    assert account["email"].startswith("excel-smoke-") and account["email"].endswith("@example.com")
    async with AsyncMongoClient(settings.mongodb_uri.get_secret_value()) as client:
        db = client[settings.mongodb_database]
        user = await db.users.find_one({"email": account["email"]})
        if user:
            assert await db.workspaces.count_documents({"owner_id": user["_id"]}) == 0
            await db.sessions.delete_many({"user_id": user["_id"]})
            await db.users.delete_one({"_id": user["_id"], "email": account["email"]})


with httpx2.Client(base_url=BASE + "/api/", headers=headers, timeout=30, trust_env=False) as http:
    def login():
        response = http.post("auth/login", json=account)
        assert response.status_code == 200
        http.headers["X-CSRF-Token"] = response.json()["csrf_token"]

    try:
        assert http.post("auth/register", json=account).status_code == 201
        login()
        response = http.post("workspaces", json={"name": "Synthetic Excel smoke"})
        assert response.status_code == 201
        workspace = response.json()["id"]
        base = f"workspaces/{workspace}/files"
        whole = xlsx([["УТ", "Диалог"], ["001", "Whole dialogue"], ["002", "Another dialogue"]])
        lines = xlsx([["УТ клиента", "Реплика", "Роль"], ["b", "First", "Operator"],
                      ["a", "Other", "Client"], ["b", "Second", "Client"]])
        infinity = xlsx([["id_infinity_connection", "role_name", "text", "begin_time", "УТ Головного клиента", "Головной клиент", "end_time", "duration", "operator_sentiment", "client_negative_totalweight", "info_event"],
            ["conn-a", "Operator", "Late", 3, "same-client", "Synthetic company", 4, 1, 0.5, 2, "late-event"],
            ["conn-b", "Client", "Other call", 2, "same-client", "Synthetic company", 3, 1, None, 0, "other-event"],
            ["conn-a", "Client", "Early", 1, "same-client", "Synthetic company", 2, 1, -0.5, 3, "early-event"],
            ["conn-a", "Operator", "Equal time", 1, "same-client", "Synthetic company", None, None, None, None, None],
            ["conn-a", "Supervisor", "Missing time", None, "same-client", "Synthetic company", None, None, None, None, "custom-role"]])
        for source, expected_format, expected_messages in ((whole, "dialogues", 2), (lines, "utterances", 3), (infinity, "infinity", 5)):
            response = http.post(base, files={"file": ("same-name.xlsx", source)})
            assert response.status_code == 201, response.text
            meta = response.json()
            assert meta["format"] == expected_format and meta["dialogue_count"] == 2
            assert meta["utterance_count"] == expected_messages
            path = base + "/" + meta["id"]
            assert http.get(path).json() == meta
            assert http.get(path + "/download").content == source
            assert http.get(path + "/dialogues?offset=1&limit=1").json()["total"] == 2
            dialogue = http.get(path + "/dialogues?limit=1").json()["items"][0]
            detail = http.get(path + "/dialogues/" + dialogue["id"] + "?limit=1").json()
            assert len(detail["utterances"]) == 1
            if expected_format == "utterances":
                assert detail["utterances"][0]["text"] == "First"
                second = http.get(path + "/dialogues/" + dialogue["id"] + "?offset=1&limit=1").json()
                assert second["utterances"][0]["text"] == "Second"
            if expected_format == "infinity":
                assert dialogue["external_id"] == "conn-a" and detail["utterance_count"] == 4
                assert detail["utterances"][0]["text"] == "Early"
                metadata = detail["utterances"][0]["metadata"]
                assert metadata["info_event"] == "early-event" and metadata["УТ Головного клиента"] == "same-client"
                full = http.get(path + "/dialogues/" + dialogue["id"]).json()
                assert [message["text"] for message in full["utterances"]] == ["Early", "Equal time", "Late", "Missing time"]
                assert full["metadata"]["id_infinity_connection"] == "conn-a"
            print(f"{expected_format}: 2 dialogues / {expected_messages} messages; upload 201, preview/download 200")
        print("Primary three-format fixtures: 6 dialogues / 10 messages")
        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(lambda _: http.post(base, files={"file": ("same-name.xlsx", whole)}), range(2)))
        assert all(response.status_code == 201 for response in responses)
        assert responses[0].json()["id"] != responses[1].json()["id"]
        assert http.get(base).json()["total"] == 5
        imported = http.get(base).json()["items"]
        assert sum(item["dialogue_count"] for item in imported) == 10
        assert sum(item["utterance_count"] for item in imported) == 14
        print("Including two parallel regression uploads: 5 files / 10 dialogues / 14 messages")
        assert http.post(base, files={"file": ("broken.xlsx", b"broken")}).status_code == 422
        assert http.get(base).json()["total"] == 5
        assert http.post(base, files={"file": ("blocked.xlsx", whole)}, headers={"X-CSRF-Token": "wrong"}).status_code == 403
        assert http.delete(f"workspaces/{workspace}").status_code == 409
        print("Invalid XLSX: 422 without partial import; CSRF: 403; nonempty workspace deletion: 409")
        for meta in http.get(base).json()["items"]:
            assert http.delete(base + "/" + meta["id"]).status_code == 204
            assert http.get(base + "/" + meta["id"]).status_code == 404
        assert http.get(base).json()["total"] == 0
        assert http.delete(f"workspaces/{workspace}").status_code == 204
        workspace = None
        assert http.post("auth/logout", json={}).status_code == 204
        print("File deletion: 204, resources unavailable afterwards; empty workspace deleted")
    finally:
        if workspace:
            # Cleanup is restricted to the workspace created above with this synthetic account.
            login()
            base = f"workspaces/{workspace}/files"
            while True:
                response = http.get(base)
                if response.status_code == 404: break
                response.raise_for_status()
                items = response.json()["items"]
                if not items: break
                for meta in items:
                    http.delete(base + "/" + meta["id"]).raise_for_status()
            deleted = http.delete(f"workspaces/{workspace}")
            assert deleted.status_code in (204, 404)
        asyncio.run(cleanup_account())
        print("Synthetic user, workspace, raw files and MongoDB resources cleaned up")
