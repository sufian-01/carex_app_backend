import uuid
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.errors import AppError, forbidden
from app.core.security import decode_token
from app.models import User

bearer = HTTPBearer(auto_error=False)
DB = Annotated[AsyncSession, Depends(get_db)]


async def current_user(db: DB, cred: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
    if cred is None:
        raise AppError(401, "not_authenticated", "Sign in required")
    data = decode_token(cred.credentials, "access")
    user = await db.get(User, uuid.UUID(data["sub"]))
    if user is None or not user.is_active:
        raise AppError(401, "invalid_token", "Account not found or disabled")
    return user


def require_role(*roles: str):
    async def dep(user: Annotated[User, Depends(current_user)]) -> User:
        if user.role not in roles:
            raise forbidden("This action is not available for your account type")
        return user

    return dep


CurrentUser = Annotated[User, Depends(current_user)]
Customer = Annotated[User, Depends(require_role("customer"))]
Provider = Annotated[User, Depends(require_role("provider"))]
Admin = Annotated[User, Depends(require_role("admin"))]
