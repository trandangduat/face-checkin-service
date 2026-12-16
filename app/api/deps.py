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
    DomainError,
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


@contextmanager
def open_check_in_session() -> Iterator[Session]:
    """Open a DB session using V03 audit-preserving commit and rollback rules."""
    session = get_session_factory()()

    try:
        yield session

    # Chỉ giữ audit khi NoFaceDetected/UnmatchedFace đã có record_id; lỗi khác phải rollback.
    except (NoFaceDetected, UnmatchedFace) as exc:
        if exc.record_id is not None:
            try:
                session.commit()
            except BaseException:
                session.rollback()
                raise
        else:
            session.rollback()
        raise

    except DomainError:
        session.rollback()
        raise

    except BaseException:
        session.rollback()
        raise

    else:
        try:
            session.commit()
        except BaseException:
            session.rollback()
            raise

    finally:
        session.close()


@contextmanager
def open_request_session(request: Request) -> Iterator[Session]:
    """Open a DB session for a request, honoring `get_session` overrides in tests."""
    session_override = request.app.dependency_overrides.get(get_session)
    if session_override is None:
        with open_check_in_session() as session:
            yield session
        return

    provided = session_override()
    if isinstance(provided, Iterator):
        session = next(provided)
        try:
            yield session
        except BaseException as exc:
            try:
                provided.throw(exc)
            except StopIteration:
                return
        else:
            try:
                next(provided)
            except StopIteration:
                return
    else:
        yield provided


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
    check_ins = SQLAlchemyCheckInRepository(session)
    return CheckInService(
        check_ins,
        SQLAlchemyFaceProfileRepository(session),
        embedder,
        threshold=get_settings().similarity_threshold,
        resolve_full_name=check_ins.get_user_full_name,
    )


def get_check_in_read_service(request: Request) -> Iterator[CheckInReadService]:
    """Provide check-in history operations without initializing `FaceEmbedder`."""
    override = request.app.dependency_overrides.get(get_check_in_service)
    if override is not None:
        yield override()
        return
    with open_request_session(request) as session:
        yield CheckInReadService(SQLAlchemyCheckInRepository(session))


def get_device_service(session: SessionDependency) -> DeviceService:
    return DeviceService(SQLAlchemyDeviceRepository(session))


UserServiceDependency = Annotated[UserService, Depends(get_user_service)]
FaceProfileServiceDependency = Annotated[FaceProfileService, Depends(get_face_profile_service)]
CheckInServiceDependency = Annotated[CheckInService, Depends(get_check_in_service)]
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
