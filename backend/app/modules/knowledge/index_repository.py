from datetime import timedelta
from uuid import uuid4
from pymongo import ReturnDocument
from app.modules.workspaces.service import utc_now

BUSY_STAGES = ["queued", "running", "cleanup", "cleanup_running"]


class IndexRepository:
    def __init__(self, database):
        self.documents, self.bases = database.knowledge_documents, database.knowledge_bases

    async def ensure_indexes(self):
        await self.documents.create_index([("status", 1), ("index_stage", 1), ("index_queued_at", 1)])
        await self.documents.create_index([("index_stage", 1), ("index_lease_until", 1)])

    async def schedule(self, workspace, knowledge, document, settings, operation):
        now = utc_now()
        return await self.documents.find_one_and_update({"_id": document, "workspace_id": workspace,
            "knowledge_base_id": knowledge, "storage_state": "ready", "status": {"$in": ["uploaded", "indexed", "failed"]},
            "index_stage": {"$nin": BUSY_STAGES}, "index_reservation_released": {"$ne": False}},
            {"$set": {"status": "processing", "index_stage": "queued", "index_job_id": uuid4().hex,
                "index_operation": operation, "index_reservation_released": False, "index_queued_at": now,
                "index_started_at": None, "index_finished_at": None, "index_duration_seconds": None,
                "index_error": None, "chunk_count": 0, "index_progress": 0, "index_model": settings.embedding_model,
                "index_collection": settings.qdrant_collection, "index_chunk_size": settings.knowledge_chunk_size,
                "index_chunk_overlap": settings.knowledge_chunk_overlap},
             "$addToSet": {"index_collections": settings.qdrant_collection}}, return_document=ReturnDocument.AFTER)

    async def claim(self, worker, lease_seconds, timeout_seconds):
        now = utc_now()
        return await self.documents.find_one_and_update({"status": "processing", "index_stage": "queued", "storage_state": "ready"},
            {"$set": {"index_stage": "running", "index_worker_id": worker, "index_claim_token": uuid4().hex,
                "index_started_at": now, "index_lease_until": now + timedelta(seconds=lease_seconds),
                "index_deadline_at": now + timedelta(seconds=timeout_seconds)}}, sort=[("index_queued_at", 1), ("_id", 1)],
            return_document=ReturnDocument.AFTER)

    def active_query(self, job):
        now = utc_now()
        return {"_id": job["_id"], "index_job_id": job["index_job_id"], "index_claim_token": job["index_claim_token"],
            "status": "processing", "index_stage": "running", "index_lease_until": {"$gt": now}, "index_deadline_at": {"$gt": now}}

    async def active(self, job):
        return await self.documents.find_one(self.active_query(job), {"_id": 1}) is not None

    async def heartbeat(self, job, lease_seconds):
        result = await self.documents.update_one(self.active_query(job), {"$set": {"index_lease_until": utc_now() + timedelta(seconds=lease_seconds)}})
        return result.matched_count == 1

    async def progress(self, job, value):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 99:
            raise ValueError("Index progress must be an integer between 0 and 99")
        result = await self.documents.update_one(self.active_query(job), {"$max": {"index_progress": value}})
        return result.matched_count == 1

    async def finish(self, job, chunks):
        now = utc_now()
        result = await self.documents.update_one(self.active_query(job), {"$set": {"status": "indexed", "index_stage": "completed",
            "chunk_count": chunks, "index_progress": 100, "index_finished_at": now,
            "index_duration_seconds": (now - job["index_started_at"]).total_seconds()},
            "$unset": {"index_claim_token": "", "index_lease_until": ""}})
        return result.matched_count == 1

    async def fail(self, job, error, cleanup_grace):
        now = utc_now()
        query = {"_id": job["_id"], "index_job_id": job["index_job_id"], "index_claim_token": job["index_claim_token"],
            "index_stage": "running", "index_lease_until": {"$gt": now}}
        await self.documents.update_one(query, {"$set": {"status": "failed", "index_stage": "cleanup", "index_error": error,
            "index_finished_at": now, "index_duration_seconds": (now - job["index_started_at"]).total_seconds(),
            "index_cleanup_after": now + timedelta(seconds=cleanup_grace)}, "$unset": {"index_claim_token": "", "index_lease_until": ""}})

    async def expire(self, cleanup_grace):
        now = utc_now()
        await self.documents.update_many({"status": "processing", "index_stage": "running", "$or": [
            {"index_lease_until": {"$lte": now}}, {"index_deadline_at": {"$lte": now}}]},
            [{"$set": {"status": "failed", "index_stage": "cleanup", "index_finished_at": now,
                "index_duration_seconds": {"$divide": [{"$subtract": [now, "$index_started_at"]}, 1000]},
                "index_error": "Worker индексации потерян или превышено время выполнения; требуется очистка и ручной повтор",
                "index_cleanup_after": now + timedelta(seconds=cleanup_grace)}},
             {"$unset": ["index_claim_token", "index_lease_until"]}])

    async def claim_cleanup(self, timeout):
        now = utc_now()
        return await self.documents.find_one_and_update({"status": "failed", "$or": [
            {"index_stage": "cleanup", "index_cleanup_after": {"$lte": now}},
            {"index_stage": "cleanup_running", "index_lease_until": {"$lte": now}}]},
            {"$set": {"index_stage": "cleanup_running", "index_claim_token": uuid4().hex,
                "index_lease_until": now + timedelta(seconds=timeout)}}, return_document=ReturnDocument.AFTER)

    async def finish_cleanup(self, job):
        await self.documents.update_one({"_id": job["_id"], "index_job_id": job["index_job_id"],
            "index_stage": "cleanup_running", "index_claim_token": job["index_claim_token"]},
            {"$set": {"index_stage": "completed", "chunk_count": 0}, "$unset": {"index_claim_token": "", "index_lease_until": ""}})

    async def release_finished(self):
        async for job in self.documents.find({"status": {"$in": ["indexed", "failed"]},
            "index_stage": "completed", "index_reservation_released": False}).limit(100):
            await self.bases.update_one({"_id": job["knowledge_base_id"], "workspace_id": job["workspace_id"]},
                {"$pull": {"active_operations": job["index_operation"]}})
            await self.documents.update_one({"_id": job["_id"], "index_job_id": job["index_job_id"]},
                {"$set": {"index_reservation_released": True}})
