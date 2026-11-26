import secrets

from fastapi import Depends, HTTPException, Request

from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import UserResponse
from app.modules.auth.service import AuthService, public_user


def get_auth_service(request: Request) -> AuthService:
    return AuthService(AuthRepository(request.app.state.database), request.app.state.settings)


async def get_current_session(
    request: Request, service: AuthService = Depends(get_auth_service),
) -> tuple[dict, dict]:
    user, session = await service.authenticate(
        request.cookies.get(request.app.state.settings.session_cookie_name)
    )
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        supplied = request.headers.get("x-csrf-token", "")
        if not supplied.isascii() or not secrets.compare_digest(supplied, session["csrf_token"]):
            raise HTTPException(403, "CSRF-проверка не пройдена")
    return user, session


async def get_current_user(current: tuple[dict, dict] = Depends(get_current_session)) -> UserResponse:
    """Use this dependency for every future protected API, including mutations."""
    return public_user(current[0])


def require_json(request: Request) -> None:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Ожидается application/json")
