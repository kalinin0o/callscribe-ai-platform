from fastapi import APIRouter, Depends, Request, Response

from app.modules.auth.dependencies import get_current_user, require_json
from app.modules.auth.schemas import UserResponse
from app.modules.workspaces.repository import WorkspaceRepository
from app.modules.workspaces.schemas import WorkspaceInput, WorkspaceResponse
from app.modules.workspaces.service import WorkspaceService

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


def get_workspace_service(request: Request) -> WorkspaceService:
    return WorkspaceService(WorkspaceRepository(request.app.state.database))


@router.post("", response_model=WorkspaceResponse, status_code=201, dependencies=[Depends(require_json)])
async def create_workspace(
    data: WorkspaceInput, user: UserResponse = Depends(get_current_user),
    service: WorkspaceService = Depends(get_workspace_service),
):
    return await service.create(data, user.id)


@router.get("", response_model=list[WorkspaceResponse])
async def list_workspaces(
    user: UserResponse = Depends(get_current_user), service: WorkspaceService = Depends(get_workspace_service),
):
    return await service.list_owned(user.id)


@router.get("/{workspace_id}", response_model=WorkspaceResponse)
async def get_workspace(
    workspace_id: str, user: UserResponse = Depends(get_current_user),
    service: WorkspaceService = Depends(get_workspace_service),
):
    return await service.get_owned(workspace_id, user.id)


@router.patch("/{workspace_id}", response_model=WorkspaceResponse, dependencies=[Depends(require_json)])
async def rename_workspace(
    workspace_id: str, data: WorkspaceInput, user: UserResponse = Depends(get_current_user),
    service: WorkspaceService = Depends(get_workspace_service),
):
    return await service.rename(workspace_id, user.id, data)


@router.delete("/{workspace_id}", status_code=204)
async def delete_workspace(
    workspace_id: str, user: UserResponse = Depends(get_current_user),
    service: WorkspaceService = Depends(get_workspace_service),
):
    await service.delete(workspace_id, user.id)
    return Response(status_code=204)
