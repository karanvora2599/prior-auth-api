import logging
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response

from prior_auth import correlation
from prior_auth.api import admin, member, office, reviewer
from prior_auth.clock import Clock, SystemClock
from prior_auth.config import Settings, get_settings
from prior_auth.db import make_session_factory
from prior_auth.errors import install_error_handlers, unexpected_error_response

DESCRIPTION = """
Prior authorization requests: provider offices submit them, reviewers decide them.

**Start with [docs/integration-guide.md](https://github.com/karanvora2599/prior-auth-api/blob/main/docs/integration-guide.md)**
for authentication, idempotent retries, error handling and the request lifecycle.

Each kind of caller has its own section below, and a token only works for its role's
endpoints.
"""

access_log = logging.getLogger("prior_auth.access")


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler()
    handler.addFilter(correlation.CorrelationIdLogFilter())
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(correlation_id)s] %(message)s")
    )
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)


def create_app(settings: Settings | None = None, clock: Clock | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="Prior Authorization API", version="1.0.0", description=DESCRIPTION)
    app.state.settings = settings
    app.state.clock = clock or SystemClock()
    app.state.session_factory = make_session_factory(settings.database_url)

    install_error_handlers(app)
    app.middleware("http")(_correlate_and_log)

    app.include_router(office.submission_router)
    app.include_router(office.router)
    app.include_router(member.router)
    app.include_router(reviewer.router)
    app.include_router(admin.router)

    @app.get("/health", include_in_schema=False)
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


async def _correlate_and_log(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    token = correlation.start(request.headers.get(correlation.HEADER))
    try:
        try:
            response = await call_next(request)
        except Exception:
            response = unexpected_error_response()
        response.headers[correlation.HEADER] = correlation.current_correlation_id()
        # Log the route template (/v1/office/requests/{request_id}), never query strings or
        # bodies, so the access log holds no patient data.
        route = request.scope.get("route")
        access_log.info(
            "%s %s -> %s",
            request.method,
            getattr(route, "path", request.url.path),
            response.status_code,
        )
        return response
    finally:
        correlation.end(token)


def app_from_environment() -> FastAPI:
    """Entry point for uvicorn: ``uvicorn prior_auth.main:app_from_environment --factory``."""
    settings = get_settings()
    configure_logging(settings.log_level)
    return create_app(settings)
