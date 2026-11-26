from fastapi import APIRouter, Depends, Query, Request, Response, UploadFile, File
from fastapi.responses import FileResponse as DownloadResponse

from app.infrastructure.storage import FileStorage
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.schemas import UserResponse
from app.modules.files.repository import FileRepository
from app.modules.files.schemas import FileResponse, FilePage, DialoguePage, DialogueResponse
from app.modules.files.service import FileService
from app.modules.workspaces.repository import WorkspaceRepository

router = APIRouter(prefix="/workspaces/{workspace_id}/files", tags=["files"])


def get_file_service(request: Request):
    return FileService(FileRepository(request.app.state.database), WorkspaceRepository(request.app.state.database),
                       FileStorage(request.app.state.settings.storage_root), request.app.state.settings)


@router.post("", response_model=FileResponse, status_code=201)
async def upload_file(workspace_id: str, file: UploadFile = File(...),
                      user: UserResponse = Depends(get_current_user), service: FileService = Depends(get_file_service)):
    try:
        return await service.upload(workspace_id, user.id, file)
    finally:
        await file.close()


@router.get("", response_model=FilePage)
async def list_files(workspace_id: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
                     user: UserResponse = Depends(get_current_user), service: FileService = Depends(get_file_service)):
    return await service.list(workspace_id, user.id, offset, limit)


@router.get("/{file_id}", response_model=FileResponse)
async def get_file(workspace_id: str, file_id: str, user: UserResponse = Depends(get_current_user),
                   service: FileService = Depends(get_file_service)):
    return await service.get(workspace_id, user.id, file_id)


@router.get("/{file_id}/download")
async def download_file(workspace_id: str, file_id: str, user: UserResponse = Depends(get_current_user),
                        service: FileService = Depends(get_file_service)):
    path, name = await service.download(workspace_id, user.id, file_id)
    return DownloadResponse(path, filename=name, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            headers={"X-Content-Type-Options": "nosniff"})


@router.delete("/{file_id}", status_code=204)
async def delete_file(workspace_id: str, file_id: str, user: UserResponse = Depends(get_current_user),
                      service: FileService = Depends(get_file_service)):
    await service.delete(workspace_id, user.id, file_id)
    return Response(status_code=204)


@router.get("/{file_id}/dialogues", response_model=DialoguePage)
async def list_dialogues(workspace_id: str, file_id: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
                         user: UserResponse = Depends(get_current_user), service: FileService = Depends(get_file_service)):
    return await service.dialogues(workspace_id, user.id, file_id, offset, limit)


@router.get("/{file_id}/dialogues/{dialogue_id}", response_model=DialogueResponse, response_model_exclude_unset=True)
async def get_dialogue(workspace_id: str, file_id: str, dialogue_id: str, offset: int = Query(0, ge=0),
                       limit: int = Query(50, ge=1, le=100), user: UserResponse = Depends(get_current_user),
                       service: FileService = Depends(get_file_service)):
    return await service.dialogue(workspace_id, user.id, file_id, dialogue_id, offset, limit)
