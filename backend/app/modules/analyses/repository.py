from datetime import timedelta
from uuid import uuid4
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from pymongo.asynchronous.database import AsyncDatabase
from app.modules.workspaces.service import utc_now


TIMEOUT_ERROR = "Превышено время выполнения анализа"


class AnalysisRepository:
    def __init__(self, database: AsyncDatabase):
        self.collection = database.analyses
        self.files = database.files
        self.results = database.analysis_results

    async def ensure_indexes(self):
        await self.collection.create_index([("owner_id", 1), ("idempotency_key", 1)], unique=True,
            partialFilterExpression={"idempotency_key": {"$type": "string"}})
        await self.collection.create_index([("owner_id", 1), ("active_slot", 1)], unique=True,
            partialFilterExpression={"status": {"$in": ["queued", "running"]}, "active_slot": {"$type": "int"}})
        await self.results.create_index([("analysis_id", 1), ("dialogue_id", 1)], unique=True)
        await self.results.create_index([("analysis_id", 1), ("position", 1)])
        await self.collection.create_index([("status", 1), ("created_at", 1), ("_id", 1)])
        await self.collection.create_index([("status", 1), ("lease_until", 1)])
        await self.collection.create_index([("workspace_id", 1), ("owner_id", 1), ("created_at", -1), ("_id", -1)])

    async def assign_legacy_slots(self, owner_id):
        # Legacy active jobs also consume slots; CAS + unique index arbitrate parallel startup.
        async for job in self.collection.find({"owner_id": owner_id, "status": {"$in": ["queued", "running"]}, "active_slot": {"$exists": False}}):
            slot = 0
            while True:
                try:
                    await self.collection.update_one({"_id": job["_id"], "status": {"$in": ["queued", "running"]}, "active_slot": {"$exists": False}}, {"$set": {"active_slot": slot}})
                    break
                except DuplicateKeyError:
                    slot += 1

    async def create(self, document):
        await self.collection.insert_one(document)

    async def by_key(self, owner_id, key):
        return await self.collection.find_one({"owner_id": owner_id, "idempotency_key": key})

    async def mark_call(self, job, dialogue_id):
        result = await self.collection.update_one(self.active_query(job), {"$set": {
            "uncertain_calls": True, "inflight_dialogue_id": dialogue_id}})
        if result.matched_count != 1:
            raise ValueError("Analysis lease is no longer active")

    async def clear_call(self, job):
        result = await self.collection.update_one(self.active_query(job), {
            "$set": {"uncertain_calls": False}, "$unset": {"inflight_dialogue_id": ""}})
        if result.matched_count != 1:
            raise ValueError("Analysis lease is no longer active")

    async def requeue(self, job, slot):
        # Include the attempt generation: a delayed POST must not resume a later failure (ABA).
        changed = await self.collection.update_one({"_id": job["_id"], "owner_id": job["owner_id"],
            "workspace_id": job["workspace_id"], "status": "failed", "reservation_released": True,
            "resume_count": job.get("resume_count", {"$exists": False})},
            {"$set": {"status": "queued", "progress": 0, "active_slot": slot, "error": None,
                "finished_at": None, "result": None, "reservation_released": False,
                "uncertain_calls": False, "call_tracking": True},
             "$inc": {"resume_count": 1}, "$unset": {"inflight_dialogue_id": ""}})
        return changed.matched_count == 1

    async def get_owned(self, workspace_id, owner_id, analysis_id):
        return await self.collection.find_one({"_id": analysis_id, "workspace_id": workspace_id, "owner_id": owner_id})

    async def list_owned(self, workspace_id, owner_id, offset, limit):
        query = {"workspace_id": workspace_id, "owner_id": owner_id}
        items = await self.collection.find(query).sort([("created_at", -1), ("_id", -1)]).skip(offset).limit(limit).to_list()
        return items, await self.collection.count_documents(query)

    async def claim(self, worker_id, lease_seconds, timeout_seconds):
        now = utc_now()
        return await self.collection.find_one_and_update({"status": "queued"}, {"$set": {
            "status": "running", "worker_id": worker_id, "claim_token": uuid4().hex,
            "started_at": now, "lease_until": now + timedelta(seconds=lease_seconds),
            "deadline_at": now + timedelta(seconds=timeout_seconds),
        }}, sort=[("created_at", 1), ("_id", 1)], return_document=ReturnDocument.AFTER)

    def active_query(self, job):
        now = utc_now()
        return {"_id": job["_id"], "status": "running", "claim_token": job["claim_token"],
                "lease_until": {"$gt": now}, "deadline_at": {"$gt": now},
                "$expr": {"$and": [{"$gt": ["$lease_until", "$$NOW"]}, {"$gt": ["$deadline_at", "$$NOW"]}]}}

    async def heartbeat(self, job, lease_seconds):
        result = await self.collection.update_one(self.active_query(job), {"$set": {
            "lease_until": utc_now() + timedelta(seconds=lease_seconds),
        }})
        return result.matched_count == 1

    async def progress(self, job, value):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 99:
            raise ValueError("Progress must be an integer from 0 to 99")
        query = self.active_query(job)
        query["progress"] = {"$lte": value}
        result = await self.collection.update_one(query, {"$set": {"progress": value}})
        return result.matched_count == 1

    async def finish(self, job, *, error=None, result=None):
        # A timeout can end a task at its deadline; an expired lease still fences its old worker.
        conditions = [{"$gt": ["$lease_until", "$$NOW"]}]
        query = {"_id": job["_id"], "status": "running", "claim_token": job["claim_token"],
                 "$expr": {"$and": conditions}}
        update = {"status": "failed" if error else "succeeded", "error": error, "result": result}
        if error is None:
            conditions.append({"$gt": ["$deadline_at", "$$NOW"]})
            update["progress"] = 100
        changed = await self.collection.update_one(query, {"$set": update, "$currentDate": {"finished_at": True},
            "$unset": {"lease_until": "", "claim_token": ""}})
        return changed.matched_count == 1

    async def finish_expired(self, job):
        """Settle only our still-leased attempt after its absolute deadline, never write success."""
        changed = await self.collection.update_one({
            "_id": job["_id"], "status": "running", "claim_token": job["claim_token"],
            "$expr": {"$and": [{"$gt": ["$lease_until", "$$NOW"]}, {"$lte": ["$deadline_at", "$$NOW"]}]},
        }, {"$set": {"status": "failed", "error": TIMEOUT_ERROR, "result": None},
            "$currentDate": {"finished_at": True}, "$unset": {"lease_until": "", "claim_token": ""}})
        return changed.matched_count == 1

    async def expire_abandoned(self):
        now = utc_now()
        await self.collection.update_many({"status": "running", "$or": [
            {"lease_until": {"$lte": now}}, {"deadline_at": {"$lte": now}},
        ]}, {"$set": {"status": "failed", "finished_at": now, "error": "Worker потерян или истекло время выполнения", "result": None},
             "$unset": {"lease_until": "", "claim_token": ""}})

    async def release_finished_files(self):
        # Persistent flag makes cleanup retryable after DB interruptions and worker restarts.
        now = utc_now()
        jobs = self.collection.find({"status": {"$in": ["succeeded", "failed"]}, "reservation_released": False}).limit(100)
        async for job in jobs:
            token = uuid4().hex
            claimed = await self.collection.update_one({"_id": job["_id"], "status": {"$in": ["succeeded", "failed"]},
                "reservation_released": False, "$or": [{"cleanup_until": {"$exists": False}}, {"cleanup_until": {"$lte": now}}]},
                {"$set": {"cleanup_token": token, "cleanup_until": now + timedelta(seconds=60)}})
            if claimed.matched_count != 1:
                continue
            await self.files.update_one({"_id": job["file_id"], "workspace_id": job["workspace_id"]},
                                        {"$pull": {"active_analysis_ids": job["_id"]}})
            await self.collection.update_one({"_id": job["_id"], "cleanup_token": token, "status": {"$in": ["succeeded", "failed"]}},
                {"$set": {"reservation_released": True}, "$unset": {"cleanup_token": "", "cleanup_until": ""}})


    async def save_dialogue_result(self, job, position, result):
        # Commit the small response on the fenced job first. It is a durable outbox,
        # not another LLM mechanism: lost acknowledgement can be reconciled safely.
        pending = {"dialogue_id": result.dialogue_id, "position": position,
                   "data": result.model_dump(exclude_unset=True)}
        changed = await self.collection.update_one(self.active_query(job), {"$set": {"pending_result": pending}})
        if changed.matched_count != 1:
            raise ValueError("Analysis lease is no longer active")
        await self.persist_pending({**job, "pending_result": pending})

    async def persist_pending(self, job):
        pending = job.get("pending_result")
        if not pending:
            return
        await self.results.update_one({"analysis_id": job["_id"], "dialogue_id": pending["dialogue_id"]},
            {"$setOnInsert": {"_id": f'{job["_id"]}:{pending["dialogue_id"]}', "analysis_id": job["_id"],
                "position": pending["position"], **pending["data"]}}, upsert=True)
        # Projection is idempotent. Do not clear an unrelated, newer attempt's marker.
        await self.collection.update_one({"_id": job["_id"], "pending_result.dialogue_id": pending["dialogue_id"]},
            {"$unset": {"pending_result": ""}})

    async def list_results(self, analysis_id, offset, limit):
        query = {"analysis_id": analysis_id}
        items = await self.results.find(query).sort("position", 1).skip(offset).limit(limit).to_list()
        return items, await self.results.count_documents(query)


    async def record_llm_usage(self, job, model, usage):
        update = {}
        if model is not None:
            update["$addToSet"] = {"llm_models": model}
        if usage is not None:
            update["$inc"] = {f"llm_usage.{name}": value for name, value in usage.model_dump().items()}
        if update:
            result = await self.collection.update_one(self.active_query(job), update)
            if result.matched_count != 1:
                raise ValueError("Analysis lease is no longer active")
