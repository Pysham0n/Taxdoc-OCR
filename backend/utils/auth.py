from fastapi import APIRouter, HTTPException, Depends, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, EmailStr, Field
from passlib.context import CryptContext
from datetime import datetime, timedelta
from typing import Optional
from jose import jwt
from dotenv import load_dotenv
import logging
import os

logger = logging.getLogger(__name__)

load_dotenv()

# Router
auth_router = APIRouter(prefix="/api/auth", tags=["Authentication"])

# Security
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
security = HTTPBearer()

# JWT Configuration
SECRET_KEY = os.getenv("JWT_SECRET_KEY")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24  # 24 hours


# Pydantic Models
class LoginRequest(BaseModel):
    """Login request model"""
    email: str = Field(..., description="User email or username")
    password: str = Field(..., min_length=6, description="User password")


class ResetPasswordRequest(BaseModel):
    """Reset password request model"""
    email: EmailStr = Field(..., description="User email")
    newPassword: str = Field(..., min_length=6, alias="newPassword", description="New password")


class TokenResponse(BaseModel):
    """Token response model"""
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserResponse(BaseModel):
    """User response model"""
    email: str
    name: Optional[str] = None
    role: str = "user"


# Helper Functions
def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its hash"""
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    """Hash a password"""
    return pwd_context.hash(password)


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """
    Create JWT access token
    
    Args:
        data: Data to encode in token
        expires_delta: Token expiration time
        
    Returns:
        Encoded JWT token
    """
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


def decode_token(token: str) -> dict:
    """
    Decode and verify JWT token
    
    Args:
        token: JWT token to decode
        
    Returns:
        Decoded token data
        
    Raises:
        HTTPException: If token is invalid or expired
    """
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=401,
            detail="Token expiré"
        )
    except jwt.JWTError:
        raise HTTPException(
            status_code=401,
            detail="Token invalide"
        )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security)
) -> dict:
    """
    Get current authenticated user from token
    
    Args:
        credentials: HTTP Bearer credentials
        
    Returns:
        User data from token
    """
    token = credentials.credentials
    payload = decode_token(token)
    
    email = payload.get("sub")
    if email is None:
        raise HTTPException(
            status_code=401,
            detail="Token invalide"
        )
    
    return {"email": email, "role": payload.get("role", "user")}


# Database Helper (Replace with your actual database logic)
async def get_user_from_db(email: str, db_manager) -> Optional[dict]:
    """
    Get user from database
    
    Args:
        email: User email
        db_manager: Database manager instance
        
    Returns:
        User dict or None
    """
    try:
        async with db_manager.get_connection() as conn:
            query = "SELECT email, password_hash, name, role FROM users WHERE email = $1"
            user = await conn.fetchrow(query, email)
            
            if user:
                return dict(user)
            return None
            
    except Exception as e:
        logger.error(f"Error fetching user from database: {e}")
        return None


async def update_user_password(email: str, new_password_hash: str, db_manager) -> bool:
    """
    Update user password in database
    
    Args:
        email: User email
        new_password_hash: New hashed password
        db_manager: Database manager instance
        
    Returns:
        True if successful, False otherwise
    """
    try:
        async with db_manager.get_connection() as conn:
            query = """
            UPDATE users 
            SET password_hash = $1, updated_at = NOW() 
            WHERE email = $2
            RETURNING email
            """
            result = await conn.fetchrow(query, new_password_hash, email)
            return result is not None
            
    except Exception as e:
        logger.error(f"Error updating user password: {e}")
        return False


# API Endpoints
@auth_router.post("/login", response_model=TokenResponse)
async def login(request: Request, login_data: LoginRequest):
    """
    Login endpoint
    
    Authenticates user and returns JWT token
    """
    try:
        db_manager = request.app.state.db
        
        # Get user from database
        user = await get_user_from_db(login_data.email.lower(), db_manager)
        
        # For development: allow admin/admin
        if login_data.email == "admin" and login_data.password == "admin":
            logger.info(f"Admin login successful (dev mode)")
            
            access_token = create_access_token(
                data={"sub": "admin", "role": "admin"}
            )
            
            return TokenResponse(
                access_token=access_token,
                token_type="bearer",
                expires_in=ACCESS_TOKEN_EXPIRE_MINUTES * 60
            )
        
        # Verify user exists and password is correct
        if not user or not verify_password(login_data.password, user.get("password_hash", "")):
            logger.warning(f"Failed login attempt for email: {login_data.email}")
            raise HTTPException(
                status_code=401,
                detail="Email ou mot de passe incorrect"
            )
        
        # Create access token
        access_token = create_access_token(
            data={
                "sub": user["email"],
                "role": user.get("role", "user")
            }
        )
        
        logger.info(f"Successful login for user: {user['email']}")
        
        return TokenResponse(
            access_token=access_token,
            token_type="bearer",
            expires_in=ACCESS_TOKEN_EXPIRE_MINUTES * 60
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Login error: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Erreur lors de la connexion"
        )


@auth_router.post("/reset-password")
async def reset_password(request: Request, reset_data: ResetPasswordRequest):
    """
    Reset password endpoint
    
    Resets user password after validation
    """
    try:
        db_manager = request.app.state.db
        
        # Check if user exists
        user = await get_user_from_db(reset_data.email.lower(), db_manager)
        
        if not user:
            logger.warning(f"Password reset attempt for non-existent email: {reset_data.email}")
            raise HTTPException(
                status_code=404,
                detail="Adresse e-mail introuvable"
            )
        
        # Hash new password
        new_password_hash = get_password_hash(reset_data.newPassword)
        
        # Update password in database
        success = await update_user_password(
            reset_data.email.lower(),
            new_password_hash,
            db_manager
        )
        
        if not success:
            raise HTTPException(
                status_code=500,
                detail="Erreur lors de la réinitialisation du mot de passe"
            )
        
        logger.info(f"Password reset successful for user: {reset_data.email}")
        
        return {
            "message": "Mot de passe réinitialisé avec succès",
            "email": reset_data.email
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Password reset error: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Erreur lors de la réinitialisation du mot de passe"
        )


@auth_router.get("/me", response_model=UserResponse)
async def get_current_user_info(
    request: Request,
    current_user: dict = Depends(get_current_user)
):
    """
    Get current user information
    
    Requires valid JWT token
    """
    try:
        db_manager = request.app.state.db
        
        # Get full user info from database
        user = await get_user_from_db(current_user["email"], db_manager)
        
        if not user:
            raise HTTPException(
                status_code=404,
                detail="Utilisateur introuvable"
            )
        
        return UserResponse(
            email=user["email"],
            name=user.get("name"),
            role=user.get("role", "user")
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting user info: {e}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Erreur lors de la récupération des informations"
        )


@auth_router.post("/logout")
async def logout(current_user: dict = Depends(get_current_user)):
    """
    Logout endpoint
    
    Currently just validates token. In production, you might want to blacklist tokens.
    """
    logger.info(f"User logged out: {current_user['email']}")
    return {"message": "Déconnexion réussie"}
