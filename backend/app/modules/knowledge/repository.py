from pymongo import ReturnDocument


class KnowledgeRepository:
    def __init__(self, database):
        self.database = database
        self.bases, self.documents = database.knowledge_bases, database.knowledge_documents

    async def ensure_indexes(self):
        await self.bases.create_index([("workspace_id", 1), ("created_at", -1), ("_id", -1)])
        await self.documents.create_index([("workspace_id", 1), ("knowledge_base_id", 1), ("created_at", -1), ("_id", -1)])

    async def create(self, document):
        await self.bases.insert_one(document)

    async def get(self, workspace, knowledge):
        return await self.bases.find_one({"_id": knowledge, "workspace_id": workspace})

    async def list(self, workspace, offset, limit):
        query = {"workspace_id": workspace}
        return await self.bases.find(query).sort([("created_at", -1), ("_id", -1)]).skip(offset).limit(limit).to_list(), await self.bases.count_documents(query)

    async def update(self, workspace, knowledge, changes):
        return await self.bases.find_one_and_update({"_id": knowledge, "workspace_id": workspace, "state": "active"},
            {"$set": changes}, return_document=ReturnDocument.AFTER)

    async def reserve(self, workspace, knowledge, operation):
        result = await self.bases.update_one({"_id": knowledge, "workspace_id": workspace, "state": "active"},
            {"$addToSet": {"active_operations": operation}})
        return result.matched_count == 1

    async def release(self, workspace, knowledge, operation):
        await self.bases.update_one({"_id": knowledge, "workspace_id": workspace}, {"$pull": {"active_operations": operation}})

    async def mark_deleting(self, workspace, knowledge):
        result = await self.bases.update_one({"_id": knowledge, "workspace_id": workspace, "active_operations": {"$size": 0}},
            {"$set": {"state": "deleting"}})
        return result.matched_count == 1

    async def remove(self, workspace, knowledge):
        await self.bases.delete_one({"_id": knowledge, "workspace_id": workspace, "state": "deleting"})

    async def begin_document(self, document):
        await self.documents.insert_one(document)

    async def publish_document(self, workspace, knowledge, document, size):
        return await self.documents.find_one_and_update({"_id": document, "workspace_id": workspace, "knowledge_base_id": knowledge},
            {"$set": {"size": size, "storage_state": "ready"}}, return_document=ReturnDocument.AFTER)

    async def list_documents(self, workspace, knowledge, offset, limit):
        query = {"workspace_id": workspace, "knowledge_base_id": knowledge, "storage_state": "ready"}
        return await self.documents.find(query).sort([("created_at", -1), ("_id", -1)]).skip(offset).limit(limit).to_list(), await self.documents.count_documents(query)

    async def get_document(self, workspace, knowledge, document):
        return await self.documents.find_one({"_id": document, "workspace_id": workspace, "knowledge_base_id": knowledge,
            "storage_state": {"$in": ["ready", "deleting"]}})

    async def mark_document_deleting(self, workspace, knowledge, document):
        result = await self.documents.update_one({"_id": document, "workspace_id": workspace, "knowledge_base_id": knowledge,
            "status": {"$ne": "processing"}, "index_stage": {"$nin": ["queued", "running", "cleanup", "cleanup_running"]},
            "index_reservation_released": {"$ne": False}}, {"$set": {"storage_state": "deleting"}})
        return result.matched_count == 1

    async def remove_document(self, workspace, knowledge, document):
        await self.documents.delete_one({"_id": document, "workspace_id": workspace, "knowledge_base_id": knowledge})

    async def all_documents(self, workspace, knowledge):
        async for document in self.documents.find({"workspace_id": workspace, "knowledge_base_id": knowledge}):
            yield document


    async def remove_created(self, workspace, knowledge):
        await self.bases.delete_one({"_id": knowledge, "workspace_id": workspace})


    async def searchable_documents(self, workspace, knowledge, document_ids=None):
        query = {"workspace_id": workspace, "knowledge_base_id": knowledge, "status": "indexed",
            "storage_state": "ready", "index_stage": "completed", "index_job_id": {"$type": "string"},
            "index_collection": {"$type": "string"}, "index_model": {"$in": ["mxbai-embed-large", "mxbai-embed-large:latest"]}}
        if document_ids is not None:
            query["_id"] = {"$in": document_ids}
        return await self.documents.find(query, {"filename": 1, "index_job_id": 1, "index_collection": 1, "index_model": 1}).to_list()
