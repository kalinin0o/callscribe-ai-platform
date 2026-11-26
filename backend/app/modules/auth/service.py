import asyncio
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from app.config import Settings
from app.modules.auth.repository import AuthRepository
from app.modules.auth.schemas import RegisterRequest, LoginRequest, UserResponse

hasher = PasswordHasher()
# Unknown emails also perform an Argon2 verification to avoid the fast failure path.
_dummy_hash = hasher.hash(secrets.token_urlsafe(32))


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def public_user(user: dict) -> UserResponse:
    return UserResponse(id=user["_id"], email=user["email"], created_at=user["created_at"])


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


class AuthService:
    def __init__(self, repository: AuthRepository, settings: Settings):
        self.repository = repository
        self.settings = settings

    async def register(self, data: RegisterRequest) -> UserResponse:
        user = {
            "_id": uuid4().hex,
            "email": str(data.email),
            "password_hash": await asyncio.to_thread(hasher.hash, data.password.get_secret_value()),
            "created_at": datetime.now(UTC),
        }
        try:
            # The unique MongoDB index, not a pre-check, arbitrates concurrent registrations.
            await self.repository.create_user(user)
        except DuplicateKeyError:
            raise HTTPException(409, "Регистрация с этим email недоступна") from None
        return public_user(user)

    async def login(self, data: LoginRequest, old_token: str | None = None) -> tuple[dict, str, str]:
        user = await self.repository.get_user_by_email(str(data.email))
        password = data.password.get_secret_value()
        password_hash = user["password_hash"] if user else _dummy_hash
        valid = await asyncio.to_thread(verify_password, password_hash, password)
        if not valid or user is None:
            raise HTTPException(401, "Неверный email или пароль")
        if hasher.check_needs_rehash(password_hash):
            new_hash = await asyncio.to_thread(hasher.hash, password)
            await self.repository.update_password_hash(user["_id"], new_hash)
        token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        await self.repository.create_session({
            "_id": hash_session_token(token),
            "user_id": user["_id"],
            "csrf_token": csrf_token,
            "created_at": now,
            "expires_at": now + timedelta(seconds=self.settings.session_lifetime_seconds),
        })
        if old_token:
            await self.repository.revoke_session(hash_session_token(old_token))
        return user, token, csrf_token

    async def authenticate(self, token: str | None) -> tuple[dict, dict]:
        if not token or len(token) != 43:
            raise HTTPException(401, "Требуется авторизация")
        session = await self.repository.get_active_session(hash_session_token(token), datetime.now(UTC))
        if session is None:
            raise HTTPException(401, "Требуется авторизация")
        user = await self.repository.get_user(session["user_id"])
        if user is None:
            raise HTTPException(401, "Требуется авторизация")
        return user, session

    async def logout(self, session: dict) -> None:
        await self.repository.revoke_session(session["_id"])
