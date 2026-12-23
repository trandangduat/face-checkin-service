from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.api.authentication import AuthenticatedUser
from app.api.rate_limit import TokenBucketRateLimiter
from app.core.config import get_settings
from app.core.security import Argon2PasswordHasher
from app.domain import NoFaceDetected, UnmatchedFace
from app.domain.entities import Role, User
from app.domain.errors import (
    InvalidToken,
    PermissionDenied,
)
from app.domain.ports import FaceEmbedder, PasswordHasher
from app.ml import BoundedFaceEmbedder, InsightFaceEmbedder
from app.repositories import (
    SQLAlchemyCheckInRepository,
    SQLAlchemyDeviceRepository,
    SQLAlchemyFaceProfileRepository,
    SQLAlchemyUserRepository,
)
from app.services import (
    CheckInReadService,
    CheckInService,
    DeviceService,
    FaceProfileService,
    UserService,
)


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    if settings.database_url.startswith("sqlite"):
        return create_engine(
            settings.database_url,
            connect_args={"check_same_thread": False},
            pool_pre_ping=True,
        )
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
    )


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False, autoflush=False)


def _safe_commit(session: Session) -> None:
    try:
        session.commit()
    except BaseException:
        session.rollback()
        raise


@contextmanager
def open_check_in_session() -> Iterator[Session]:
    """Open a DB session; commit failed check-ins only when an audit row exists."""
    session = get_session_factory()()
    try:
        yield session
    except (NoFaceDetected, UnmatchedFace) as exc:
        if exc.record_id is not None:
            _safe_commit(session)
        else:
            session.rollback()
        raise
    except BaseException:
        session.rollback()
        raise
    else:
        _safe_commit(session)
    finally:
        session.close()


def get_session() -> Iterator[Session]:
    with open_check_in_session() as session:
        yield session


@lru_cache
def get_embedder() -> FaceEmbedder:
    settings = get_settings()
    embedder: FaceEmbedder = InsightFaceEmbedder(model_name=settings.embedding_model)
    if settings.inference_bulkhead_enabled:
        return BoundedFaceEmbedder(
            embedder,
            max_concurrent=settings.inference_max_concurrent,
            wait_ms=settings.inference_wait_ms,
        )
    return embedder


def get_embedder_loaded() -> bool:
    """Return whether `get_embedder()` has initialized its cached model instance."""
    return get_embedder.cache_info().currsize > 0


@lru_cache
def get_password_hasher() -> PasswordHasher:
    return Argon2PasswordHasher()


@lru_cache
def get_rate_limiter() -> TokenBucketRateLimiter:
    settings = get_settings()
    return TokenBucketRateLimiter(
        max_requests=settings.rate_limit_requests,
        window_seconds=settings.rate_limit_window_seconds,
    )


SessionDependency = Annotated[Session, Depends(get_session)]
EmbedderDependency = Annotated[FaceEmbedder, Depends(get_embedder)]
HasherDependency = Annotated[PasswordHasher, Depends(get_password_hasher)]


def get_user_service(session: SessionDependency, hasher: HasherDependency) -> UserService:
    return UserService(SQLAlchemyUserRepository(session), hasher)


def get_face_profile_service(
    session: SessionDependency,
    embedder: EmbedderDependency,
) -> FaceProfileService:
    return FaceProfileService(
        SQLAlchemyFaceProfileRepository(session),
        SQLAlchemyUserRepository(session),
        embedder,
    )


def get_check_in_service(
    session: SessionDependency,
    embedder: EmbedderDependency,
) -> CheckInService:
    return CheckInService(
        SQLAlchemyCheckInRepository(session),
        SQLAlchemyFaceProfileRepository(session),
        embedder,
        threshold=get_settings().similarity_threshold,
    )


def get_check_in_read_service(session: SessionDependency) -> CheckInReadService:
    """Read check-in history without loading FaceEmbedder."""
    return CheckInReadService(SQLAlchemyCheckInRepository(session))


def get_device_service(session: SessionDependency) -> DeviceService:
    return DeviceService(SQLAlchemyDeviceRepository(session))


UserServiceDependency = Annotated[UserService, Depends(get_user_service)]
FaceProfileServiceDependency = Annotated[FaceProfileService, Depends(get_face_profile_service)]
CheckInReadServiceDependency = Annotated[CheckInReadService, Depends(get_check_in_read_service)]
DeviceServiceDependency = Annotated[DeviceService, Depends(get_device_service)]

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login")
TokenDependency = Annotated[str, Depends(oauth2_scheme)]


def get_current_user(request: Request, _token: TokenDependency) -> User:
    # OAuth2 khai báo bảo mật cho Swagger; middleware đã xác thực JWT và tải user.
    principal = request.user
    if not isinstance(principal, AuthenticatedUser):
        raise InvalidToken()
    return principal.user


CurrentUserDependency = Annotated[User, Depends(get_current_user)]


def require_admin(current_user: CurrentUserDependency) -> User:
    if current_user.role is not Role.ADMIN:
        raise PermissionDenied("Administrator role is required")
    return current_user


AdminUserDependency = Annotated[User, Depends(require_admin)]
