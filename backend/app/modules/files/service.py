import asyncio
import logging
import re
from pathlib import PurePosixPath
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException, UploadFile

from app.config import Settings
from app.infrastructure.io import run_io
from app.infrastructure.excel import InvalidExcel, parse_excel
from app.infrastructure.storage import FileStorage
from app.modules.files.repository import FileRepository
from app.modules.files.schemas import FileResponse, FilePage, DialogueSummary, DialoguePage, DialogueResponse, UtteranceResponse
from app.modules.workspaces.repository import WorkspaceRepository
from app.modules.workspaces.service import utc_now

logger = logging.getLogger(__name__)


def public_file(document):
    return FileResponse(id=document["_id"], **{key: document[key] for key in FileResponse.model_fields if key != "id"})


def summary(document):
    return DialogueSummary(id=document["_id"], external_id=document["external_id"], utterance_count=document["utterance_count"])


class FileService:
    def __init__(self, repository: FileRepository, workspaces: WorkspaceRepository, storage: FileStorage, settings: Settings):
        self.repository, self.workspaces, self.storage, self.settings = repository, workspaces, storage, settings

    async def require_owner(self, workspace_id, owner_id):
        if await self.workspaces.get_owned(workspace_id, owner_id) is None:
            raise HTTPException(404, "Ресурс не найден")

    async def require_file(self, workspace_id, owner_id, file_id, statuses=("ready",)):
        await self.require_owner(workspace_id, owner_id)
        document = await self.repository.get(workspace_id, file_id, statuses)
        if document is None:
            raise HTTPException(404, "Ресурс не найден")
        return document

    async def _purge(self, workspace_id, owner_id, file_id):
        await self.repository.remove_children(file_id)
        await run_io(self.storage.remove, workspace_id, file_id)
        await self.repository.remove_metadata(file_id)
        await self.workspaces.release_file(workspace_id, owner_id, file_id)

    async def upload(self, workspace_id: str, owner_id: str, upload: UploadFile):
        # Bound importer lifetime; reconciliation only fences attempts after this deadline.
        async with asyncio.timeout(self.settings.analysis_recovery_grace_seconds / 2):
            return await self._upload(workspace_id, owner_id, upload)

    async def _upload(self, workspace_id: str, owner_id: str, upload: UploadFile):
        await self.require_owner(workspace_id, owner_id)
        name = re.sub(r"[\x00-\x1f\x7f]", "_", PurePosixPath((upload.filename or "").replace("\\", "/")).name)[:255]
        if not name or not name.lower().endswith(".xlsx"):
            raise HTTPException(422, "Поддерживаются только файлы .xlsx")
        file_id = uuid4().hex
        # Reservation and workspace deletion arbitrate atomically on the workspace document.
        if not await self.workspaces.reserve_file(workspace_id, owner_id, file_id):
            raise HTTPException(404, "Ресурс не найден")
        try:
            await self.repository.begin({"_id": file_id, "workspace_id": workspace_id, "name": name,
                                         "created_at": utc_now(), "import_deadline": utc_now() + timedelta(seconds=self.settings.analysis_recovery_grace_seconds / 2), "status": "importing"})
            size = 0
            with self.storage.open_new(workspace_id, file_id) as target:
                while chunk := await upload.read(64 * 1024):
                    size += len(chunk)
                    if size > self.settings.max_upload_bytes:
                        raise HTTPException(413, "Превышен допустимый размер файла")
                    await run_io(target.write, chunk)
            if size == 0:
                raise HTTPException(422, "Файл пуст")
            parsed = await run_io(parse_excel, self.storage.path(workspace_id, file_id),
                                             self.settings.max_excel_rows, self.settings.max_xlsx_unpacked_bytes)
            await self.repository.save_dialogues(file_id, parsed)
            await self.repository.publish(file_id, {
                "size_bytes": size, "format": parsed.format, "row_count": parsed.rows,
                "dialogue_count": len(parsed.dialogues),
                "utterance_count": sum(len(item.messages) for item in parsed.dialogues),
            })
            return public_file(await self.repository.get(workspace_id, file_id))
        except BaseException as exc:
            # Publish may have committed even if MongoDB lost its acknowledgement.
            # If the confirmation read also fails, leave recovery markers intact.
            published = await self.repository.get(workspace_id, file_id)
            if published is not None:
                if isinstance(exc, asyncio.CancelledError):
                    raise
                return public_file(published)
            await asyncio.shield(self._purge(workspace_id, owner_id, file_id))
            if isinstance(exc, InvalidExcel):
                raise HTTPException(422, str(exc)) from None
            raise

    async def list(self, workspace_id, owner_id, offset, limit):
        await self.require_owner(workspace_id, owner_id)
        items, total = await self.repository.list(workspace_id, offset, limit)
        return FilePage(items=[public_file(item) for item in items], total=total, offset=offset, limit=limit)

    async def get(self, workspace_id, owner_id, file_id):
        return public_file(await self.require_file(workspace_id, owner_id, file_id))

    async def download(self, workspace_id, owner_id, file_id):
        document = await self.require_file(workspace_id, owner_id, file_id)
        path = self.storage.path(workspace_id, file_id)
        if not path.is_file():
            raise HTTPException(404, "Ресурс не найден")
        return path, document["name"]

    async def delete(self, workspace_id, owner_id, file_id):
        await self.require_file(workspace_id, owner_id, file_id, ("ready", "deleting"))
        if not await self.repository.mark_deleting(file_id):
            raise HTTPException(409, "Файл используется задачами анализа; дождитесь их завершения")
        await self._purge(workspace_id, owner_id, file_id)

    async def dialogues(self, workspace_id, owner_id, file_id, offset, limit):
        document = await self.require_file(workspace_id, owner_id, file_id)
        items = await self.repository.list_dialogues(file_id, offset, limit)
        return DialoguePage(items=[summary(item) for item in items], total=document["dialogue_count"], offset=offset, limit=limit)

    async def dialogue(self, workspace_id, owner_id, file_id, dialogue_id, offset, limit):
        await self.require_file(workspace_id, owner_id, file_id)
        document = await self.repository.get_dialogue(file_id, dialogue_id)
        if document is None:
            raise HTTPException(404, "Ресурс не найден")
        items = await self.repository.list_utterances(file_id, dialogue_id, offset, limit)
        return DialogueResponse(**summary(document).model_dump(),
            utterances=[UtteranceResponse(**{key: item[key] for key in UtteranceResponse.model_fields if key in item}) for item in items],
            **({"metadata": document["metadata"]} if document.get("metadata") else {}),
            offset=offset, limit=limit)
