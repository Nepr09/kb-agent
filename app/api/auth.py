import uuid
from typing import Annotated

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jwt.exceptions import InvalidTokenError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.limits import (
    check_ip_rate_limit,
    check_login_rate_limit,
    check_register_rate_limit,
)
from app.core.security import create_access_token, get_password_hash, verify_password
from app.db.models import Organization, User
from app.db.session import get_db
from app.schemas import Token, UserCreate, UserResponse

router = APIRouter(prefix="/auth", tags=["Authentication"])
# auto_error=False: токен можно передать и через httpOnly-cookie, и через Bearer.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)

# Имя httpOnly-cookie с access-токеном.
ACCESS_TOKEN_COOKIE = "access_token"

@router.post("/register", response_model=UserResponse)
async def register(
    request: Request,
    user_in: UserCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
):
    # Ограничиваем массовое создание аккаунтов/организаций с одного IP.
    client_host = request.client.host if request.client else "unknown"
    await check_register_rate_limit(client_host)
    # Сравниваем без учёта регистра, чтобы "Test@Example.com" и "test@example.com"
    # не создавали двух пользователей с одним и тем же адресом.
    result = await db.execute(
        select(User).where(func.lower(User.email) == user_in.email.lower())
    )
    if result.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="User with this email already exists")

    # Нельзя присоединиться к существующей организации только по её названию:
    # это позволяло бы любому зарегистрироваться в чужой компании.
    result = await db.execute(
        select(Organization).where(
            func.lower(Organization.name) == user_in.org_name.lower()
        )
    )
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Organization with this name already exists. Ask an administrator for an invitation.",
        )

    org = Organization(name=user_in.org_name)
    db.add(org)
    await db.flush()

    # Первый (и единственный) пользователь новой организации получает права администратора.
    new_user = User(
        email=user_in.email.lower(),
        hashed_password=get_password_hash(user_in.password),
        org_id=org.id,
        is_admin=True,
    )
    db.add(new_user)
    try:
        await db.commit()
    except IntegrityError:
        # Защита от гонки при одновременной регистрации одинакового email/названия org.
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User or organization with these details already exists",
        )
    await db.refresh(new_user)
    return new_user

@router.post("/login", response_model=Token)
async def login(
    request: Request,
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    response: Response,
    db: Annotated[AsyncSession, Depends(get_db)],
):
    # Ограничиваем перебор паролей: ключ = IP + email, плюс общий лимит по IP.
    client_host = request.client.host if request.client else "unknown"
    await check_ip_rate_limit(client_host)
    await check_login_rate_limit(
        f"{client_host}:{form_data.username.strip().lower()}"
    )

    result = await db.execute(
        select(User).where(
            func.lower(User.email) == form_data.username.strip().lower()
        )
    )
    user = result.scalar_one_or_none()

    if not user or not verify_password(form_data.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is disabled",
        )
    access_token = create_access_token(subject=str(user.id))

    # Кладём токен в httpOnly-cookie: JS его не прочитает (защита от XSS).
    # Bearer-токен по-прежнему возвращаем для API-клиентов и тестов.
    response.set_cookie(
        key=ACCESS_TOKEN_COOKIE,
        value=access_token,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        httponly=True,
        secure=settings.ENVIRONMENT.lower() in {"prod", "production"},
        samesite="lax",
        path="/",
    )
    return {"access_token": access_token, "token_type": "bearer"}


@router.post("/logout")
async def logout(response: Response):
    """Удаляет httpOnly-cookie с access-токеном."""
    response.delete_cookie(ACCESS_TOKEN_COOKIE, path="/")
    return {"message": "Logged out"}

async def get_current_user(
    request: Request,
    token: Annotated[str | None, Depends(oauth2_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    # Приоритет у Bearer-заголовка, иначе берём токен из httpOnly-cookie.
    token = token or request.cookies.get(ACCESS_TOKEN_COOKIE)
    if not token:
        raise credentials_exception
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        subject = payload.get("sub")
        if not subject:
            raise credentials_exception
        # Без явного парсинга некорректный "sub" приводил бы к 500 на уровне БД.
        user_id = uuid.UUID(str(subject))
    except (InvalidTokenError, ValueError, TypeError):
        raise credentials_exception

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise credentials_exception
    return user

@router.get("/me", response_model=UserResponse)
async def read_users_me(current_user: Annotated[User, Depends(get_current_user)]):
    return current_user