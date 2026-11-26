from fastapi import APIRouter, Depends, Request
from app.modules.auth.dependencies import get_current_user
from app.infrastructure.llm_registry import available_model_catalog

router = APIRouter(prefix="/llm", tags=["llm"], dependencies=[Depends(get_current_user)])


@router.get("/models")
async def models(request: Request):
    return await available_model_catalog(request.app.state.settings)
