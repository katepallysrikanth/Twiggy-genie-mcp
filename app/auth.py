import os
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash

from .db import SessionLocal  # also loads .env
from .models import User

SECRET = os.environ["JWT_SECRET"]  # no default: a guessable secret is unsafe
passwords = PasswordHash.recommended()
bearer = HTTPBearer(auto_error=False)


def create_token(user_id: int) -> str:
    expires = datetime.now(timezone.utc) + timedelta(days=30)
    return jwt.encode({"sub": str(user_id), "exp": expires}, SECRET, algorithm="HS256")


def user_from_token(token: str) -> User | None:
    """Used by the REST API now and by the MCP server later."""
    try:
        data = jwt.decode(token, SECRET, algorithms=["HS256"],
                          options={"require": ["sub", "exp"]})
        user_id = int(data["sub"])
    except (jwt.InvalidTokenError, ValueError):
        return None
    with SessionLocal() as db:
        return db.get(User, user_id)


def current_user(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> User:
    user = user_from_token(creds.credentials) if creds else None
    if not user:
        raise HTTPException(401, "Missing or invalid token")
    return user
