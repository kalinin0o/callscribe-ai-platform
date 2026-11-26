from fastapi import APIRouter, Depends, Query, Request, Header
from app.modules.auth.dependencies import get_current_user, require_json
from app.modules.auth.schemas import UserResponse
from app.modules.analyses.repository import AnalysisRepository
from app.modules.analyses.schemas import AnalysisResume, AnalysisCreate, AnalysisAccepted, AnalysisPage, AnalysisResponse, DialogueResultPage
from app.modules.analyses.service import AnalysisService
from app.modules.files.repository import FileRepository
from app.modules.workspaces.repository import WorkspaceRepository

router = APIRouter(prefix="/workspaces/{workspace_id}/analyses", tags=["analyses"])


def get_analysis_service(request: Request):
    database = request.app.state.database
    return AnalysisService(AnalysisRepository(database), WorkspaceRepository(database), FileRepository(database), request.app.state.settings)


@router.post("", response_model=AnalysisAccepted, status_code=202, dependencies=[Depends(require_json)])
async def create_analysis(workspace_id: str, data: AnalysisCreate, idempotency_key: str | None = Header(default=None, min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._:-]+$"), user: UserResponse = Depends(get_current_user),
                          service: AnalysisService = Depends(get_analysis_service)):
    return await service.create(workspace_id, user.id, data.file_id, data.question, data.provider, data.model, idempotency_key)


@router.get("", response_model=AnalysisPage, response_model_exclude_unset=True)
async def list_analyses(workspace_id: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
                        user: UserResponse = Depends(get_current_user), service: AnalysisService = Depends(get_analysis_service)):
    return await service.list(workspace_id, user.id, offset, limit)


@router.get("/{analysis_id}", response_model=AnalysisResponse, response_model_exclude_unset=True)
async def get_analysis(workspace_id: str, analysis_id: str, user: UserResponse = Depends(get_current_user),
                       service: AnalysisService = Depends(get_analysis_service)):
    return await service.get(workspace_id, user.id, analysis_id)


@router.get("/{analysis_id}/results", response_model=DialogueResultPage, response_model_exclude_unset=True)
async def get_analysis_results(workspace_id: str, analysis_id: str, offset: int = Query(0, ge=0),
                               limit: int = Query(20, ge=1, le=100), user: UserResponse = Depends(get_current_user),
                               service: AnalysisService = Depends(get_analysis_service)):
    return await service.results(workspace_id, user.id, analysis_id, offset, limit)


@router.post("/{analysis_id}/resume", response_model=AnalysisAccepted, status_code=202, dependencies=[Depends(require_json)])
async def resume_analysis(workspace_id: str, analysis_id: str, data: AnalysisResume,
                          user: UserResponse = Depends(get_current_user), service: AnalysisService = Depends(get_analysis_service)):
    return await service.resume(workspace_id, user.id, analysis_id, data.confirm_uncertain_calls)
