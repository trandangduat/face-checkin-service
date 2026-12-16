from fastapi import FastAPI
from starlette.middleware.authentication import AuthenticationMiddleware

from app.api.authentication import JWTAuthenticationBackend, authentication_error_response
from app.api.deps import get_embedder_loaded, get_engine, get_session_factory
from app.api.errors import register_error_handlers
from app.api.health import create_health_router
from app.api.observability import ObservabilityMiddleware
from app.api.v1 import api_router
from app.core.config import get_settings


def create_app() -> FastAPI:
    settings = get_settings()  # fail fast nếu thiếu biến môi trường bắt buộc
    app = FastAPI(
        title="Face Check-in Service",
        version="0.1.0",
        description="Backend check-in bằng khuôn mặt. Kiến trúc: docs/architecture.md",
    )
    register_error_handlers(app)
    app.add_middleware(
        AuthenticationMiddleware,
        backend=JWTAuthenticationBackend(get_session_factory),
        on_error=authentication_error_response,
    )
    # Added last so ObservabilityMiddleware runs outermost (even around 401 auth rejections).
    app.add_middleware(ObservabilityMiddleware)
    app.include_router(api_router)
    app.include_router(
        create_health_router(
            get_engine,
            ready_timeout_seconds=settings.ready_check_timeout_seconds,
            embedder_loaded_provider=get_embedder_loaded,
        )
    )

    return app


app = create_app()
