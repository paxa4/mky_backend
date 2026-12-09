import os
from datetime import datetime, timedelta, timezone
from jose import JWTError, jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session
import bcrypt
from dotenv import load_dotenv
from database import get_db
from models import User
from schemas import TokenData

load_dotenv()
SECRET_KEY = os.getenv("SECRET_KEY", "change-this-secret-in-production")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))
REFRESH_TOKEN_EXPIRE_DAYS = int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "14"))
ACCESS_TOKEN_TYPE = "access"
REFRESH_TOKEN_TYPE = "refresh"
EMAIL_VERIFY_TOKEN_TYPE = "email_verify"
EMAIL_VERIFY_TOKEN_EXPIRE_HOURS = int(os.getenv("EMAIL_VERIFY_TOKEN_EXPIRE_HOURS", "24"))
PASSWORD_RESET_TOKEN_TYPE = "password_reset"
PASSWORD_RESET_TOKEN_EXPIRE_MINUTES = int(os.getenv("PASSWORD_RESET_TOKEN_EXPIRE_MINUTES", "60"))

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")
optional_oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()

def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(plain.encode(), hashed.encode())
    except (AttributeError, TypeError, ValueError):
        return False

def _create_token(data: dict, token_type: str, expires_delta: timedelta) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + expires_delta
    to_encode["exp"] = expire
    to_encode["type"] = token_type
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    return _create_token(
        data=data,
        token_type=ACCESS_TOKEN_TYPE,
        expires_delta=expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
    )


def create_refresh_token(data: dict, expires_delta: timedelta | None = None) -> str:
    return _create_token(
        data=data,
        token_type=REFRESH_TOKEN_TYPE,
        expires_delta=expires_delta or timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS),
    )


def _decode_token_payload(token: str, expected_type: str) -> dict:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Невалидный токен",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        token_type = payload.get("type")
        is_legacy_access = expected_type == ACCESS_TOKEN_TYPE and token_type is None
        if token_type != expected_type and not is_legacy_access:
            raise credentials_exception
    except JWTError:
        raise credentials_exception
    return payload


def _get_user_from_token(token: str, db: Session, expected_type: str = ACCESS_TOKEN_TYPE) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Невалидный токен",
        headers={"WWW-Authenticate": "Bearer"},
    )
    payload = _decode_token_payload(token, expected_type)
    email: str | None = payload.get("sub")
    if email is None:
        raise credentials_exception
    token_data = TokenData(email=email)

    user = db.query(User).filter(User.email == token_data.email).first()
    if user is None:
        raise credentials_exception
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Учётная запись отключена")
    # ver — номер версии пароля на момент входа. После смены или сброса пароля
    # token_version растёт, и все выданные раньше access/refresh токены перестают действовать.
    # Токены без ver (выданы до появления этой проверки) считаются версией 0.
    if int(payload.get("ver", 0) or 0) != int(getattr(user, "token_version", 0) or 0):
        raise credentials_exception
    return user


def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    return _get_user_from_token(token, db)


def get_optional_current_user(
    token: str | None = Depends(optional_oauth2_scheme),
    db: Session = Depends(get_db),
) -> User | None:
    if not token:
        return None
    return _get_user_from_token(token, db)


def get_user_from_refresh_token(refresh_token: str, db: Session) -> User:
    return _get_user_from_token(refresh_token, db, expected_type=REFRESH_TOKEN_TYPE)


# ── Подтверждение почты ───────────────────────────────────────────────────────

def create_email_verification_token(email: str) -> str:
    """Токен для ссылки из письма. Тип 'email_verify' — его нельзя использовать для входа."""
    return _create_token(
        data={"sub": email},
        token_type=EMAIL_VERIFY_TOKEN_TYPE,
        expires_delta=timedelta(hours=EMAIL_VERIFY_TOKEN_EXPIRE_HOURS),
    )


def decode_email_verification_token(token: str) -> str:
    """Проверяет подпись, срок и тип токена. Возвращает email или выбрасывает HTTP 400."""
    invalid = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Ссылка подтверждения недействительна или устарела",
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        raise invalid
    if payload.get("type") != EMAIL_VERIFY_TOKEN_TYPE or not payload.get("sub"):
        raise invalid
    return payload["sub"]


# ── Сброс пароля ──────────────────────────────────────────────────────────────

def create_password_reset_token(email: str, token_version: int) -> str:
    """
    Токен для ссылки «сбросить пароль». Тип 'password_reset' — для входа он не годится.
    ver — номер версии пароля пользователя: после смены пароля номер растёт,
    и эта ссылка перестаёт работать (одноразовость).
    """
    return _create_token(
        data={"sub": email, "ver": int(token_version or 0)},
        token_type=PASSWORD_RESET_TOKEN_TYPE,
        expires_delta=timedelta(minutes=PASSWORD_RESET_TOKEN_EXPIRE_MINUTES),
    )


def decode_password_reset_token(token: str) -> tuple[str, int]:
    """Проверяет подпись, срок и тип. Возвращает (email, ver) или выбрасывает HTTP 400."""
    invalid = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Ссылка для сброса пароля недействительна или устарела. Запросите новую.",
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        raise invalid
    version = payload.get("ver")
    if payload.get("type") != PASSWORD_RESET_TOKEN_TYPE or not payload.get("sub") or not isinstance(version, int):
        raise invalid
    return payload["sub"], version
