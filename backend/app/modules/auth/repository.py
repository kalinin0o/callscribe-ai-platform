from datetime import datetime

from pymongo.asynchronous.database import AsyncDatabase


class AuthRepository:
    def __init__(self, database: AsyncDatabase):
        self.users = database.users
        self.sessions = database.sessions

    async def ensure_indexes(self) -> None:
        await self.users.create_index("email", unique=True, name="users_email_unique")
        await self.sessions.create_index("expires_at", expireAfterSeconds=0, name="sessions_expiry")
        await self.sessions.create_index("user_id", name="sessions_user")

    async def create_user(self, user: dict) -> None:
        await self.users.insert_one(user)

    async def get_user_by_email(self, email: str) -> dict | None:
        return await self.users.find_one({"email": email})

    async def get_user(self, user_id: str) -> dict | None:
        return await self.users.find_one({"_id": user_id})

    async def update_password_hash(self, user_id: str, password_hash: str) -> None:
        await self.users.update_one({"_id": user_id}, {"$set": {"password_hash": password_hash}})

    async def create_session(self, session: dict) -> None:
        await self.sessions.insert_one(session)

    async def get_active_session(self, token_hash: str, now: datetime) -> dict | None:
        return await self.sessions.find_one({"_id": token_hash, "expires_at": {"$gt": now}})

    async def revoke_session(self, token_hash: str) -> None:
        await self.sessions.delete_one({"_id": token_hash})
