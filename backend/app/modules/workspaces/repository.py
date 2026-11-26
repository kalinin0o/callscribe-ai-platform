from datetime import UTC, datetime

from pymongo import ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase


class WorkspaceRepository:
    def __init__(self, database: AsyncDatabase):
        self.collection = database.workspaces

    async def ensure_indexes(self) -> None:
        await self.collection.create_index(
            [("owner_id", 1), ("created_at", -1), ("_id", -1)], name="workspaces_owner_created",
        )

    async def create(self, workspace: dict) -> dict:
        await self.collection.insert_one(workspace)
        return workspace

    async def list_owned(self, owner_id: str) -> list[dict]:
        return await self.collection.find({"owner_id": owner_id}).sort(
            [("created_at", -1), ("_id", -1)]
        ).to_list()

    async def get_owned(self, workspace_id: str, owner_id: str) -> dict | None:
        return await self.collection.find_one({"_id": workspace_id, "owner_id": owner_id})

    async def rename_owned(self, workspace_id: str, owner_id: str, name: str, updated_at: datetime) -> dict | None:
        return await self.collection.find_one_and_update(
            {"_id": workspace_id, "owner_id": owner_id},
            {"$set": {"name": name, "updated_at": updated_at}},
            return_document=ReturnDocument.AFTER,
        )

    async def delete_owned(self, workspace_id: str, owner_id: str) -> bool:
        result = await self.collection.delete_one({"_id": workspace_id, "owner_id": owner_id,
            "$and": [
                {"$or": [{"file_ids": {"$exists": False}}, {"file_ids": {"$size": 0}}]},
                {"$or": [{"transcription_ids": {"$exists": False}}, {"transcription_ids": {"$size": 0}}]},
                {"$or": [{"knowledge_ids": {"$exists": False}}, {"knowledge_ids": {"$size": 0}}]},
            ]})
        return result.deleted_count == 1


    async def reserve_file(self, workspace_id: str, owner_id: str, file_id: str) -> bool:
        result = await self.collection.update_one({"_id": workspace_id, "owner_id": owner_id},
                                                  {"$addToSet": {"file_ids": file_id}, "$set": {f"file_reservations.{file_id}": datetime.now(UTC)}})
        return result.matched_count == 1

    async def release_file(self, workspace_id: str, owner_id: str, file_id: str):
        await self.collection.update_one({"_id": workspace_id, "owner_id": owner_id}, {"$pull": {"file_ids": file_id}, "$unset": {f"file_reservations.{file_id}": ""}})


    async def reserve_knowledge(self, workspace_id, owner_id, knowledge_id):
        result = await self.collection.update_one({"_id": workspace_id, "owner_id": owner_id},
            {"$addToSet": {"knowledge_ids": knowledge_id}})
        return result.matched_count == 1

    async def release_knowledge(self, workspace_id, owner_id, knowledge_id):
        await self.collection.update_one({"_id": workspace_id, "owner_id": owner_id}, {"$pull": {"knowledge_ids": knowledge_id}})


    async def reserve_transcription(self, workspace, owner, identifier):
        changed = await self.collection.update_one({"_id": workspace, "owner_id": owner},
            {"$addToSet": {"transcription_ids": identifier}, "$set": {f"transcription_reservations.{identifier}": datetime.now(UTC)}})
        return changed.matched_count == 1

    async def release_transcription(self, workspace, owner, identifier):
        await self.collection.update_one({"_id": workspace, "owner_id": owner},
            {"$pull": {"transcription_ids": identifier}, "$unset": {f"transcription_reservations.{identifier}": ""}})
