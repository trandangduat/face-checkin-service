"""Per-request telemetry storage and pure ASGI observability middleware."""

from __future__ import annotations

import json
import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

REQUEST_ID_HEADER = "X-Request-Id"
_REQUEST_ID_HEADER_BYTES = b"x-request-id"
MAX_REQUEST_ID_LENGTH = 128

access_logger = logging.getLogger("app.access")


def configure_access_logger(logger: logging.Logger | None = None) -> logging.Logger:
    """Ensure the structured access logger emits INFO JSON lines under default Uvicorn."""
    target = logger or access_logger
    if target.level == logging.NOTSET:
        target.setLevel(logging.INFO)
    if not target.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        target.addHandler(handler)
    return target


configure_access_logger(access_logger)


@dataclass(slots=True)
class RequestMetrics:
    """Mutable per-request telemetry collected during request handling."""

    request_id: str
    embed_ms: float | None = None
    match_ms: float | None = None
    db_ms: float | None = None
    cache_hit: bool | None = None
    device_id: int | None = None
    bulkhead_rejected: bool = False


_request_metrics: ContextVar[RequestMetrics | None] = ContextVar(
    "request_metrics",
    default=None,
)


def get_current_metrics() -> RequestMetrics | None:
    """Return the active request's metrics object, or None outside middleware."""
    return _request_metrics.get()


def get_current_request_id() -> str | None:
    """Return the active request's sanitized X-Request-Id, or None outside middleware."""
    metrics = _request_metrics.get()
    return metrics.request_id if metrics is not None else None


def record_stage_metric(
    *,
    embed_ms: float | None = None,
    match_ms: float | None = None,
    db_ms: float | None = None,
    cache_hit: bool | None = None,
    device_id: int | None = None,
    bulkhead_rejected: bool | None = None,
) -> None:
    """Record per-stage telemetry for the active request; safe no-op outside middleware."""
    metrics = _request_metrics.get()
    if metrics is None:
        return
    if embed_ms is not None:
        metrics.embed_ms = embed_ms
    if match_ms is not None:
        metrics.match_ms = match_ms
    if db_ms is not None:
        metrics.db_ms = db_ms
    if cache_hit is not None:
        metrics.cache_hit = cache_hit
    if device_id is not None:
        metrics.device_id = device_id
    if bulkhead_rejected is not None:
        metrics.bulkhead_rejected = bulkhead_rejected


def sanitize_request_id(raw: str | None) -> str:
    """Return a safe printable ASCII request ID (<=128 chars) or generate a UUID4 hex."""
    if not raw:
        return uuid4().hex
    cleaned = "".join(ch for ch in raw.strip() if 0x21 <= ord(ch) <= 0x7E)
    if not cleaned:
        return uuid4().hex
    return cleaned[:MAX_REQUEST_ID_LENGTH]


def _extract_request_id(scope: Scope) -> str:
    for name, value in scope.get("headers", ()):
        if name.lower() == _REQUEST_ID_HEADER_BYTES:
            return sanitize_request_id(value.decode("latin-1"))
    return uuid4().hex


def _build_access_log_payload(
    *,
    metrics: RequestMetrics,
    method: str,
    path: str,
    status: int,
    total_ms: float,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "request_id": metrics.request_id,
        "method": method,
        "path": path,
        "status": status,
        "total_ms": round(total_ms, 3),
    }
    if metrics.embed_ms is not None:
        payload["embed_ms"] = round(metrics.embed_ms, 3)
    if metrics.match_ms is not None:
        payload["match_ms"] = round(metrics.match_ms, 3)
    if metrics.db_ms is not None:
        payload["db_ms"] = round(metrics.db_ms, 3)
    if metrics.cache_hit is not None:
        payload["cache_hit"] = metrics.cache_hit
    if metrics.device_id is not None:
        payload["device_id"] = metrics.device_id
    if metrics.bulkhead_rejected is not None:
        payload["bulkhead_rejected"] = metrics.bulkhead_rejected
    return payload


class ObservabilityMiddleware:
    """Pure ASGI middleware for X-Request-Id propagation and structured JSON access logs."""

    def __init__(self, app: ASGIApp, *, logger: logging.Logger | None = None) -> None:
        self.app = app
        self._logger = logger if logger is not None else configure_access_logger(access_logger)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _extract_request_id(scope)
        metrics = RequestMetrics(request_id=request_id)
        token = _request_metrics.set(metrics)
        scope.setdefault("state", {})["request_id"] = request_id

        status_code = 500
        started = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            total_ms = (time.perf_counter() - started) * 1000.0
            payload = _build_access_log_payload(
                metrics=metrics,
                method=str(scope.get("method", "")),
                path=str(scope.get("path", "")),
                status=status_code,
                total_ms=total_ms,
            )
            self._logger.info(json.dumps(payload, separators=(",", ":")))
            _request_metrics.reset(token)
