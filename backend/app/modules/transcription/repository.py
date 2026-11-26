from datetime import timedelta
from uuid import uuid4
from pymongo import ReturnDocument
from app.modules.workspaces.service import utc_now

class TranscriptionRepository:
    def __init__(self, database):
        self.database = database
        self.collection = database.transcriptions

    async def ensure_indexes(self):
        await self.collection.create_index([("workspace_id", 1), ("owner_id", 1), ("created_at", -1)])
        await self.collection.create_index([("status", 1), ("created_at", 1)])
        await self.collection.create_index([("owner_id", 1), ("idempotency_key", 1)], unique=True)
        await self.collection.create_index([("owner_id", 1), ("active_slot", 1)], unique=True,
            partialFilterExpression={"status": {"$in": ["queued", "processing"]}, "active_slot": {"$type": "int"}})
        await self.database.analyses.create_index([("workspace_id", 1), ("transcription_id", 1)])

    async def get(self, workspace, owner, identifier):
        return await self.collection.find_one({"_id": identifier, "workspace_id": workspace, "owner_id": owner})

    async def by_key(self, owner, key):
        return await self.collection.find_one({"owner_id": owner, "idempotency_key": key})

    async def list(self, workspace, owner, offset, limit):
        query = {"workspace_id": workspace, "owner_id": owner, "status": {"$in": ["queued", "processing", "completed", "failed"]}}
        return await self.collection.find(query, {"text": 0, "segments": 0}).sort([("created_at", -1), ("_id", -1)]).skip(offset).limit(limit).to_list(), await self.collection.count_documents(query)

    async def claim(self, worker_id, settings):
        now = utc_now()
        return await self.collection.find_one_and_update({"status": "queued"}, {"$set": {
            "status": "processing", "worker_id": worker_id, "claim_token": uuid4().hex,
            "lease_until": now + timedelta(seconds=settings.worker_lease_seconds),
            "deadline_at": now + timedelta(seconds=settings.asr_timeout_seconds), "started_at": now,
        }, "$inc": {"attempts": 1}}, sort=[("created_at", 1)], return_document=ReturnDocument.AFTER)

    def active(self, job, deadline=True):
        conditions = [{"$gt": ["$lease_until", "$$NOW"]}]
        if deadline:
            conditions.append({"$gt": ["$deadline_at", "$$NOW"]})
        return {"_id": job["_id"], "status": "processing", "claim_token": job["claim_token"], "$expr": {"$and": conditions}}

    async def heartbeat(self, job, settings):
        changed = await self.collection.update_one(self.active(job), {"$set": {"lease_until": utc_now()+timedelta(seconds=settings.worker_lease_seconds)}})
        return changed.matched_count == 1

    async def finish(self, job, result=None, error=None):
        data = {"status": "failed" if error else "completed", "error": error}
        if result is not None:
            data.update(text=" ".join(item.text for item in result.segments),
                segments=[item.model_dump() for item in result.segments], segment_count=len(result.segments),
                model=result.model, language=result.language, asr_provider=result.provider,
                device=result.device, compute_type=result.compute_type)
        changed = await self.collection.update_one(self.active(job, deadline=error is None),
            {"$set": data, "$currentDate": {"finished_at": True}, "$unset": {"lease_until": "", "claim_token": ""}})
        return changed.matched_count == 1

    async def recover(self, settings):
        query = {"status": "processing", "$expr": {"$or": [
            {"$lte": ["$lease_until", "$$NOW"]}, {"$lte": ["$deadline_at", "$$NOW"]}]}}
        # Bounded retries are only ASR; they never create or repeat LLM analysis tasks.
        await self.collection.update_many({**query, "attempts": {"$lt": settings.asr_max_attempts}},
            {"$set": {"status": "queued", "error": None}, "$unset": {"lease_until": "", "claim_token": ""}})
        await self.collection.update_many(query, {"$set": {"status": "failed", "error": "ASR worker прерван; лимит попыток исчерпан"},
            "$currentDate": {"finished_at": True}, "$unset": {"lease_until": "", "claim_token": ""}})

    async def lock_export(self, job):
        now = utc_now()
        token = uuid4().hex
        changed = await self.collection.update_one({"_id": job["_id"], "status": "completed", "$or": [
            {"export_until": {"$exists": False}}, {"export_until": {"$lte": now}}]},
            {"$set": {"export_token": token, "export_until": now+timedelta(seconds=90)}})
        return token if changed.matched_count else None

    async def unlock_export(self, job, token):
        await self.collection.update_one({"_id": job["_id"], "export_token": token}, {"$unset": {"export_token": "", "export_until": ""}})
