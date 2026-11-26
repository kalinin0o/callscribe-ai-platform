from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, UploadFile
from app.modules.auth.dependencies import get_current_user, require_json
from app.modules.auth.schemas import UserResponse
from app.modules.analyses.schemas import AnalysisAccepted
from app.modules.transcription.schemas import AnalyzeTranscript, TranscriptionPage, TranscriptionResponse, TranscriptResponse
from app.modules.transcription.service import TranscriptionService, public

router=APIRouter(prefix="/workspaces/{workspace_id}/transcriptions",tags=["transcription"])

def service(request:Request):
    return TranscriptionService(request.app.state.database,request.app.state.settings)

Key=Header(min_length=1,max_length=128,pattern=r"^[a-zA-Z0-9._:-]+$")

@router.post("",response_model=TranscriptionResponse,status_code=202)
async def upload(workspace_id:str,file:UploadFile=File(...),language:str|None=Form(None),idempotency_key:str=Key,
                 user:UserResponse=Depends(get_current_user),api:TranscriptionService=Depends(service)):
    return await api.upload(workspace_id,user.id,file,idempotency_key,language)

@router.get("",response_model=TranscriptionPage)
async def listing(workspace_id:str,offset:int=Query(0,ge=0),limit:int=Query(20,ge=1,le=100),
                  user:UserResponse=Depends(get_current_user),api:TranscriptionService=Depends(service)):
    return await api.list(workspace_id,user.id,offset,limit)

@router.get("/{identifier}",response_model=TranscriptionResponse)
async def get(workspace_id:str,identifier:str,user:UserResponse=Depends(get_current_user),api:TranscriptionService=Depends(service)):
    return public(await api.require(workspace_id,user.id,identifier))

@router.get("/{identifier}/transcript",response_model=TranscriptResponse)
async def transcript(workspace_id:str,identifier:str,offset:int=Query(0,ge=0),limit:int=Query(50,ge=1,le=200),
                     user:UserResponse=Depends(get_current_user),api:TranscriptionService=Depends(service)):
    return await api.transcript(workspace_id,user.id,identifier,offset,limit)

@router.post("/{identifier}/retry",response_model=TranscriptionResponse,status_code=202,dependencies=[Depends(require_json)])
async def retry(workspace_id:str,identifier:str,user:UserResponse=Depends(get_current_user),api:TranscriptionService=Depends(service)):
    return await api.retry(workspace_id,user.id,identifier)

@router.post("/{identifier}/analyses",response_model=AnalysisAccepted,status_code=202,dependencies=[Depends(require_json)])
async def analyze(workspace_id:str,identifier:str,data:AnalyzeTranscript,idempotency_key:str=Key,
                  user:UserResponse=Depends(get_current_user),api:TranscriptionService=Depends(service)):
    return await api.analyze(workspace_id,user.id,identifier,data,idempotency_key)

@router.delete("/{identifier}",status_code=204)
async def delete(workspace_id:str,identifier:str,user:UserResponse=Depends(get_current_user),api:TranscriptionService=Depends(service)):
    await api.delete(workspace_id,user.id,identifier)
