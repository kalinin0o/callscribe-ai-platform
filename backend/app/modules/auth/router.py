from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, Request, Response

from app.modules.auth.dependencies import get_auth_service, get_current_session, require_json
from app.modules.auth.schemas import LoginRequest, RegisterRequest, SessionResponse, UserResponse
from app.modules.auth.service import AuthService, public_user

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/register", response_model=UserResponse, status_code=201, dependencies=[Depends(require_json)])
async def register(data: RegisterRequest, service: AuthService = Depends(get_auth_service)):
    return await service.register(data)


@router.post("/login", response_model=SessionResponse, dependencies=[Depends(require_json)])
async def login(
    data: LoginRequest, request: Request, response: Response,
    service: AuthService = Depends(get_auth_service),
):
    settings = request.app.state.settings
    user, token, csrf_token = await service.login(data, request.cookies.get(settings.session_cookie_name))
    response.set_cookie(
        key=settings.session_cookie_name, value=token,
        max_age=settings.session_lifetime_seconds,
        expires=datetime.now(UTC) + timedelta(seconds=settings.session_lifetime_seconds),
        httponly=True, secure=settings.session_cookie_secure,
        samesite=settings.session_cookie_samesite, path="/",
    )
    return SessionResponse(user=public_user(user), csrf_token=csrf_token)


@router.get("/me", response_model=SessionResponse)
async def me(current: tuple[dict, dict] = Depends(get_current_session)):
    user, session = current
    return SessionResponse(user=public_user(user), csrf_token=session["csrf_token"])


@router.post("/logout", status_code=204)
async def logout(
    request: Request, response: Response,
    current: tuple[dict, dict] = Depends(get_current_session),
    service: AuthService = Depends(get_auth_service),
):
    await service.logout(current[1])
    settings = request.app.state.settings
    response.delete_cookie(
        key=settings.session_cookie_name, path="/", httponly=True,
        secure=settings.session_cookie_secure, samesite=settings.session_cookie_samesite,
    )
