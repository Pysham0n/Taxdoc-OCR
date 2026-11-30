"""JWT authentication."""
import hashlib
import hmac
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
import jwt
from dotenv import load_dotenv
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field, field_validator
from slowapi import Limiter
from slowapi.util import get_remote_address

load_dotenv()
logger = logging.getLogger(__name__)

SECRET_KEY = os.getenv("JWT_SECRET_KEY", "")
if len(SECRET_KEY) < 32:
    raise RuntimeError("JWT_SECRET_KEY must be set to at least 32 characters (e.g. `openssl rand -hex 32`)")

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE = timedelta(hours=24)
MIN_PASSWORD_LENGTH = 8
BAD_CREDENTIALS = "Email ou mot de passe incorrect"
# Compared against when the user doesn't exist, so response time doesn't reveal which emails are registered.
_DUMMY_HASH = bcrypt.hashpw(b"dummy-password", bcrypt.gensalt()).decode()

# Shared with main.py. Behind nginx, uvicorn runs with --proxy-headers so the
# client IP (not the proxy's) is the key.
limiter = Limiter(key_func=get_remote_address, default_limits=["100/hour"])

auth_router = APIRouter(prefix="/api/auth", tags=["Authentication"])
security = HTTPBearer()


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=1, max_length=254)
    password: str = Field(..., min_length=1, max_length=128)


class ChangePasswordRequest(BaseModel):
    email: str = Field(..., min_length=1, max_length=254)
    currentPassword: str = Field(..., min_length=1, max_length=128)
    newPassword: str

    @field_validator("newPassword")
    @classmethod
    def _strength(cls, v: str) -> str:
        if len(v) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Le mot de passe doit contenir au moins {MIN_PASSWORD_LENGTH} caractères")
        if len(v.encode()) > 72:  # bcrypt ignores bytes beyond 72
            raise ValueError("Le mot de passe est trop long (72 octets maximum)")
        return v


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserResponse(BaseModel):
    email: str
    name: Optional[str] = None
    role: str = "user"


# ---------------------------------------------------------------- helpers

def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode()[:72], hashed.encode())
    except ValueError:  # malformed stored hash
        return False


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def _password_fingerprint(password_hash: str) -> str:
    return hmac.new(SECRET_KEY.encode(), password_hash.encode(), hashlib.sha256).hexdigest()[:16]


def create_access_token(user: dict) -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": user["email"],
        "pv": _password_fingerprint(user["password_hash"]),
        "iat": now,
        "exp": now + ACCESS_TOKEN_EXPIRE,
    }
    return jwt.encode(claims, SECRET_KEY, algorithm=ALGORITHM)


async def get_user_from_db(email: str, db) -> Optional[dict]:
    async with db.get_connection() as conn:
        row = await conn.fetchrow(
            "SELECT email, password_hash, name, role FROM users WHERE email = $1", email.strip().lower()
        )
    return dict(row) if row else None


async def authenticate(email: str, password: str, db) -> dict:
    user = await get_user_from_db(email, db)
    if not verify_password(password, user["password_hash"] if user else _DUMMY_HASH) or not user:
        logger.warning("Failed authentication for %s", email)
        raise HTTPException(401, BAD_CREDENTIALS)
    return user


async def get_current_user(
    request: Request, credentials: HTTPAuthorizationCredentials = Depends(security)
) -> dict:
    try:
        payload = jwt.decode(
            credentials.credentials, SECRET_KEY, algorithms=[ALGORITHM], options={"require": ["sub", "exp", "pv"]}
        )
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "Token expiré")
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Token invalide")

    user = await get_user_from_db(payload["sub"], request.app.state.db)
    if not user or not hmac.compare_digest(payload["pv"], _password_fingerprint(user["password_hash"])):
        raise HTTPException(401, "Session expirée, veuillez vous reconnecter")
    return {"email": user["email"], "name": user.get("name"), "role": user.get("role") or "user"}


# ---------------------------------------------------------------- endpoints -------------------------------------

@auth_router.post("/login", response_model=TokenResponse)
@limiter.limit("5/minute")
async def login(request: Request, body: LoginRequest):
    user = await authenticate(body.email, body.password, request.app.state.db)
    logger.info("Login: %s", user["email"])
    return TokenResponse(
        access_token=create_access_token(user), expires_in=int(ACCESS_TOKEN_EXPIRE.total_seconds())
    )


@auth_router.post("/change-password")
@limiter.limit("5/minute")
async def change_password(request: Request, body: ChangePasswordRequest):
    """Requires the current password. Revokes all existing sessions of the user."""
    db = request.app.state.db
    user = await authenticate(body.email, body.currentPassword, db)
    if body.newPassword == body.currentPassword:
        raise HTTPException(400, "Le nouveau mot de passe doit être différent de l'actuel")

    async with db.get_connection() as conn:
        await conn.execute(
            "UPDATE users SET password_hash = $1, updated_at = NOW() WHERE email = $2",
            hash_password(body.newPassword), user["email"],
        )
    logger.info("Password changed: %s", user["email"])
    return {"message": "Mot de passe modifié avec succès"}


@auth_router.get("/me", response_model=UserResponse)
async def me(user: dict = Depends(get_current_user)):
    return UserResponse(**user)


@auth_router.post("/logout")
async def logout(user: dict = Depends(get_current_user)):
    # Tokens are stateless; the client discards it. Changing the password revokes all tokens.
    return {"message": "Déconnexion réussie"}
