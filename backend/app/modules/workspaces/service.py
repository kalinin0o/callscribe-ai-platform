from datetime import UTC, datetime
from uuid import uuid4

from fastapi import HTTPException

from app.modules.workspaces.repository import WorkspaceRepository
from app.modules.workspaces.schemas import WorkspaceInput, WorkspaceResponse


def public_workspace(document: dict) -> WorkspaceResponse:
    return WorkspaceResponse(
        id=document["_id"], name=document["name"],
        created_at=document["created_at"], updated_at=document["updated_at"],
    )


def utc_now() -> datetime:
    # BSON datetime stores milliseconds; return the same precision before and after persistence.
    now = datetime.now(UTC)
    return now.replace(microsecond=(now.microsecond // 1000) * 1000)


class WorkspaceService:
    def __init__(self, repository: WorkspaceRepository):
        self.repository = repository

    async def create(self, data: WorkspaceInput, owner_id: str) -> WorkspaceResponse:
        now = utc_now()
        document = await self.repository.create({
            "_id": uuid4().hex, "owner_id": owner_id, "name": data.name,
            "created_at": now, "updated_at": now,
        })
        return public_workspace(document)

    async def list_owned(self, owner_id: str) -> list[WorkspaceResponse]:
        return [public_workspace(document) for document in await self.repository.list_owned(owner_id)]

    async def get_owned(self, workspace_id: str, owner_id: str) -> WorkspaceResponse:
        document = await self.repository.get_owned(workspace_id, owner_id)
        if document is None:
            raise HTTPException(404, "Рабочее пространство не найдено")
        return public_workspace(document)

    async def rename(self, workspace_id: str, owner_id: str, data: WorkspaceInput) -> WorkspaceResponse:
        document = await self.repository.rename_owned(workspace_id, owner_id, data.name, utc_now())
        if document is None:
            raise HTTPException(404, "Рабочее пространство не найдено")
        return public_workspace(document)

    async def delete(self, workspace_id: str, owner_id: str) -> None:
        # Do not orphan files, including uploads reserved concurrently.
        if not await self.repository.delete_owned(workspace_id, owner_id):
            if await self.repository.get_owned(workspace_id, owner_id) is not None:
                raise HTTPException(409, "Сначала удалите файлы и базы знаний рабочего пространства")
            raise HTTPException(404, "Рабочее пространство не найдено")
