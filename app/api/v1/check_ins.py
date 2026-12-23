import time
from datetime import datetime
from typing import Annotated

import numpy as np
from fastapi import APIRouter, File, Header, Path, Query, Request, Response, UploadFile, status

from app.api.deps import (
    AdminUserDependency,
    CheckInReadServiceDependency,
    CurrentUserDependency,
    get_embedder,
    get_rate_limiter,
    open_check_in_session,
)
from app.api.observability import record_stage_metric
from app.api.uploads import read_image_upload
from app.core.config import get_settings
from app.domain import (
    DeviceUnauthorized,
    FaceEmbedder,
    InferenceOverloaded,
    NoFaceDetected,
    RateLimitExceeded,
)
from app.repositories import (
    SQLAlchemyCheckInRepository,
    SQLAlchemyDeviceRepository,
    SQLAlchemyFaceProfileRepository,
)
from app.schemas import CheckInResult
from app.services import CheckInService, DeviceService

router = APIRouter(prefix="/checkins", tags=["check-ins"])


def _resolve_embedder(request: Request) -> FaceEmbedder:
    override = request.app.dependency_overrides.get(get_embedder)
    return override() if override is not None else get_embedder()


@router.post("", response_model=CheckInResult, status_code=status.HTTP_201_CREATED)
def check_in(
    request: Request,
    image: Annotated[UploadFile, File(description="A JPEG or PNG containing exactly one face")],
    x_device_key: Annotated[str | None, Header(alias="X-Device-Key")] = None,
) -> CheckInResult:
    settings = get_settings()
    db_ms_total = 0.0

    # kiosk API-key authentication
    device_id: int | None = None
    if settings.require_device_key:
        if not x_device_key or not x_device_key.strip():
            raise DeviceUnauthorized()
        auth_started = time.perf_counter()
        try:
            with open_check_in_session() as session:
                device = DeviceService(SQLAlchemyDeviceRepository(session)).authenticate_device(
                    x_device_key
                )
                device_id = device.id
        finally:
            db_ms_total += (time.perf_counter() - auth_started) * 1000.0
            record_stage_metric(device_id=device_id, db_ms=db_ms_total)

    # rate limiting before image decode or CPU-heavy inference
    if settings.rate_limit_enabled:
        client_host = request.client.host if request.client is not None else "unknown"
        rate_key = f"device:{device_id}" if device_id is not None else f"ip:{client_host}"
        allowed, retry_after = get_rate_limiter().allow(rate_key)
        if not allowed:
            raise RateLimitExceeded(retry_after=retry_after)

    payload = read_image_upload(image, max_upload_mb=settings.max_upload_mb)

    # Run face embedding outside any DB session so pooled connections aren't held during AI.
    embedder = _resolve_embedder(request)
    query_embedding: np.ndarray | None = None
    no_face_message: str | None = None
    embed_started = time.perf_counter()
    try:
        query_embedding = embedder.embed(payload)
    except InferenceOverloaded:
        record_stage_metric(
            embed_ms=(time.perf_counter() - embed_started) * 1000.0,
            bulkhead_rejected=True,
        )
        raise
    except NoFaceDetected as exc:
        no_face_message = str(exc)
    record_stage_metric(embed_ms=(time.perf_counter() - embed_started) * 1000.0)

    # Open a short DB transaction only for matching, audit insert, and name lookup.
    db_started = time.perf_counter()
    with open_check_in_session() as session:
        check_in_repo = SQLAlchemyCheckInRepository(session)
        profile_repo = SQLAlchemyFaceProfileRepository(session)
        service = CheckInService(
            check_in_repo,
            profile_repo,
            threshold=settings.similarity_threshold,
        )
        match_started = time.perf_counter()
        try:
            record = service.match_and_record(
                query_embedding,
                model_name=embedder.model_name,
                no_face_message=no_face_message,
            )
        finally:
            record_stage_metric(
                match_ms=(time.perf_counter() - match_started) * 1000.0,
                db_ms=db_ms_total + (time.perf_counter() - db_started) * 1000.0,
                cache_hit=profile_repo.last_cache_hit,
            )
        full_name = (
            check_in_repo.get_user_full_name(record.user_id)
            if record.user_id is not None
            else None
        )
    db_ms_total += (time.perf_counter() - db_started) * 1000.0
    record_stage_metric(db_ms=db_ms_total)

    result = CheckInResult.model_validate(record)
    if full_name is not None:
        result = result.model_copy(update={"full_name": full_name})
    return result


@router.get("", response_model=list[CheckInResult])
def list_check_ins(
    service: CheckInReadServiceDependency,
    current_user: CurrentUserDependency,
    user_id: Annotated[int | None, Query(gt=0)] = None,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    return service.list_check_ins_for(
        current_user,
        user_id=user_id,
        start=start,
        end=end,
        limit=limit,
    )


@router.get("/{record_id}", response_model=CheckInResult)
def get_check_in(
    record_id: Annotated[int, Path(gt=0)],
    service: CheckInReadServiceDependency,
    current_user: CurrentUserDependency,
):
    return service.get_check_in_for(current_user, record_id)


@router.delete("/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_check_in(
    record_id: Annotated[int, Path(gt=0)],
    service: CheckInReadServiceDependency,
    admin: AdminUserDependency,
) -> Response:
    service.delete_check_in_for(admin, record_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
