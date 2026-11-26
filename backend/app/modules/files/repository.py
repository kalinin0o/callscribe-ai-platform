from uuid import uuid4

from pymongo.asynchronous.database import AsyncDatabase
from pymongo import ReturnDocument


class FileRepository:
    def __init__(self, database: AsyncDatabase):
        self.files = database.files
        self.dialogues = database.dialogues
        self.utterances = database.utterances

    async def ensure_indexes(self):
        await self.files.create_index([("workspace_id", 1), ("status", 1), ("created_at", -1), ("_id", -1)])
        await self.dialogues.create_index([("file_id", 1), ("position", 1)], unique=True)
        await self.utterances.create_index([("file_id", 1), ("dialogue_id", 1), ("position", 1)], unique=True)

    async def begin(self, document: dict):
        await self.files.insert_one(document)

    async def save_dialogues(self, file_id: str, parsed):
        dialogues, utterances = [], []
        for position, item in enumerate(parsed.dialogues):
            dialogue_id = uuid4().hex
            dialogues.append({"_id": dialogue_id, "file_id": file_id, "position": position,
                              "external_id": item.external_id, "utterance_count": len(item.messages),
                              **({"metadata": item.metadata} if item.metadata else {})})
            for index, utterance in enumerate(item.messages):
                utterances.append({"_id": uuid4().hex, "file_id": file_id, "dialogue_id": dialogue_id,
                                   "position": index, "role": utterance.role, "text": utterance.text,
                                   **({"metadata": utterance.metadata} if utterance.metadata else {})})
        for collection, documents in ((self.dialogues, dialogues), (self.utterances, utterances)):
            for start in range(0, len(documents), 500):
                await collection.insert_many(documents[start:start + 500])

    async def publish(self, file_id: str, data: dict):
        changed = await self.files.update_one({"_id": file_id, "status": "importing"}, {"$set": {**data, "status": "ready"}})
        if changed.matched_count != 1:
            raise ValueError("Import was fenced by recovery")

    async def get(self, workspace_id: str, file_id: str, statuses=("ready",)):
        return await self.files.find_one({"_id": file_id, "workspace_id": workspace_id, "status": {"$in": list(statuses)}})

    async def list(self, workspace_id: str, offset: int, limit: int):
        query = {"workspace_id": workspace_id, "status": "ready", "source_kind": {"$ne": "transcription"}}
        total = await self.files.count_documents(query)
        items = await self.files.find(query).sort([("created_at", -1), ("_id", -1)]).skip(offset).limit(limit).to_list()
        return items, total

    async def mark_deleting(self, file_id: str):
        result = await self.files.update_one({"_id": file_id, "$or": [
            {"active_analysis_ids": {"$exists": False}}, {"active_analysis_ids": {"$size": 0}},
        ]}, {"$set": {"status": "deleting"}})
        return result.matched_count == 1

    async def remove_children(self, file_id: str):
        await self.utterances.delete_many({"file_id": file_id})
        await self.dialogues.delete_many({"file_id": file_id})

    async def remove_metadata(self, file_id: str):
        await self.files.delete_one({"_id": file_id})

    async def list_dialogues(self, file_id: str, offset: int, limit: int):
        return await self.dialogues.find({"file_id": file_id}).sort("position", 1).skip(offset).limit(limit).to_list()

    async def get_dialogue(self, file_id: str, dialogue_id: str):
        return await self.dialogues.find_one({"_id": dialogue_id, "file_id": file_id})

    async def list_utterances(self, file_id: str, dialogue_id: str, offset: int, limit: int):
        return await self.utterances.find({"file_id": file_id, "dialogue_id": dialogue_id}).sort(
            "position", 1).skip(offset).limit(limit).to_list()


    async def reserve_analysis(self, workspace_id, file_id, analysis_id):
        return await self.files.find_one_and_update({"_id": file_id, "workspace_id": workspace_id, "status": "ready"},
            {"$addToSet": {"active_analysis_ids": analysis_id}}, return_document=ReturnDocument.AFTER)

    async def release_analysis(self, workspace_id, file_id, analysis_id):
        await self.files.update_one({"_id": file_id, "workspace_id": workspace_id},
                                    {"$pull": {"active_analysis_ids": analysis_id}})
