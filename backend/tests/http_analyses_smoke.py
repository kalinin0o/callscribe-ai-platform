"""Docker/Nginx job smoke; optional controlled worker stop/start, synthetic data only."""
import argparse
import asyncio
from pathlib import Path
import secrets
import subprocess
import sys
import time
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import httpx2
from pymongo import AsyncMongoClient
from app.config import Settings
from excel_helpers import xlsx

parser = argparse.ArgumentParser()
parser.add_argument("--restart-worker", action="store_true")
args = parser.parse_args()
ROOT = Path(__file__).resolve().parents[2]
BASE = "http://127.0.0.1:5174"
settings = Settings()
account = {"email": f"analysis-smoke-{uuid4().hex}@example.com", "password": secrets.token_urlsafe(24)}
workspace, identifiers, stopped = None, [], False


def compose(*arguments):
    subprocess.run(["docker", "compose", *arguments], cwd=ROOT, check=True, timeout=45)


async def ensure_safe_restart():
    async with AsyncMongoClient(settings.mongodb_uri.get_secret_value()) as client:
        db = client[settings.mongodb_database]
        # Never interrupt another user's pending or running job during this check.
        assert await db.analyses.count_documents({"status": {"$in": ["queued", "running"]}}) == 0


async def cleanup_database():
    assert account["email"].startswith("analysis-smoke-") and account["email"].endswith("@example.com")
    async with AsyncMongoClient(settings.mongodb_uri.get_secret_value()) as client:
        db = client[settings.mongodb_database]
        user = await db.users.find_one({"email": account["email"]})
        if user:
            assert await db.workspaces.count_documents({"owner_id": user["_id"]}) == 0
            await db.analyses.delete_many({"owner_id": user["_id"]})
            await db.sessions.delete_many({"user_id": user["_id"]})
            await db.users.delete_one({"_id": user["_id"], "email": account["email"]})


with httpx2.Client(base_url=BASE + "/api/", headers={"Origin": BASE, "X-CSRF-Protection": "1"}, timeout=15, trust_env=False) as http:
    def login():
        response = http.post("auth/login", json=account)
        assert response.status_code == 200
        http.headers["X-CSRF-Token"] = response.json()["csrf_token"]

    def wait_terminal(path):
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            response = http.get(path)
            response.raise_for_status()
            job = response.json()
            assert 0 <= job["progress"] <= 100
            if job["status"] in ("succeeded", "failed"):
                return job
            time.sleep(0.25)
        raise AssertionError("Worker did not complete the synthetic task")

    try:
        assert http.post("auth/register", json=account).status_code == 201
        login()
        workspace = http.post("workspaces", json={"name": "Synthetic analysis smoke"}).json()["id"]
        source = xlsx([["УТ клиента", "Реплика", "Роль"], ["a", "First", "Operator"],
                        ["b", "Other", "Client"], ["a", "Second", "Client"]])
        response = http.post(f"workspaces/{workspace}/files", files={"file": ("synthetic.xlsx", source)})
        assert response.status_code == 201
        file_id = response.json()["id"]
        base = f"workspaces/{workspace}/analyses"
        if args.restart_worker:
            asyncio.run(ensure_safe_restart())
            compose("stop", "worker")
            stopped = True
        for _ in range(2):
            response = http.post(base, json={"file_id": file_id})
            assert response.status_code == 202
            assert response.json()["status"] == "queued"
            identifiers.append(response.json()["analysis_id"])
        assert len(set(identifiers)) == 2
        assert http.get(base).json()["total"] == 2
        if stopped:
            assert all(http.get(base + "/" + identifier).json()["status"] == "queued" for identifier in identifiers)
            assert http.get("health").status_code == 200
            assert http.delete(f"workspaces/{workspace}/files/{file_id}").status_code == 409
            print("Worker stopped: API remains available, two jobs persisted as queued; source file protected")
            compose("start", "worker")
            stopped = False
        for identifier in identifiers:
            job = wait_terminal(base + "/" + identifier)
            assert job["status"] == "succeeded" and job["progress"] == 100
            assert job["result"] == {"handler": "local-test", "dialogues": 2, "messages": 3}
            assert job["created_at"] <= job["started_at"] <= job["finished_at"]
            assert job["error"] is None and "claim_token" not in job
        print("Two independent jobs: 202 -> succeeded, progress 100, timestamps and local result valid")
        for identifier in identifiers:
            assert http.get(base + "/" + identifier).status_code == 200
        deadline = time.monotonic() + 10
        while True:
            response = http.delete(f"workspaces/{workspace}/files/{file_id}")
            if response.status_code == 204: break
            assert response.status_code == 409 and time.monotonic() < deadline
            time.sleep(0.25)
        assert http.get(base).json()["total"] == 2
        print("Completed history remains accessible after deleting the synthetic source")
        assert http.delete(f"workspaces/{workspace}").status_code == 204
        workspace = None
    finally:
        if stopped:
            compose("start", "worker")
        if workspace:
            login()
            for identifier in identifiers:
                wait_terminal(f"workspaces/{workspace}/analyses/{identifier}")
            files = http.get(f"workspaces/{workspace}/files").json()["items"]
            for file in files:
                deadline = time.monotonic() + 10
                while True:
                    response = http.delete(f'workspaces/{workspace}/files/{file["id"]}')
                    if response.status_code in (204, 404): break
                    assert response.status_code == 409 and time.monotonic() < deadline
                    time.sleep(0.25)
            assert http.delete(f"workspaces/{workspace}").status_code in (204, 404)
        asyncio.run(cleanup_database())
        print("Synthetic analyses, source, workspace, sessions and user cleaned up")
