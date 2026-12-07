"""Every error leaves the API in one shape, based on RFC 9457 "problem details":

    {
      "type": "about:blank", "status": 422, "code": "submission_rejected",
      "title": "...", "detail": "...", "correlation_id": "...",
      "errors": [{"field": "procedures[0].units", "code": "...", "message": "..."}]
    }

Partner integrations can branch on ``code`` (stable) and show ``message`` to people.
"""

import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from prior_auth.correlation import current_correlation_id
from prior_auth.problems import Problem

logger = logging.getLogger(__name__)

PROBLEM_JSON = "application/problem+json"


class ApiError(Exception):
    """Raise from anywhere in request handling to send a problem response."""

    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        detail: str | None = None,
        problems: Sequence[Problem] = (),
    ) -> None:
        super().__init__(title)
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.problems = problems


def not_found(what: str = "Prior authorization request") -> ApiError:
    # Used both for "doesn't exist" and "exists but you may not see it", so that callers
    # cannot probe for other people's requests.
    return ApiError(404, "not_found", f"{what} not found.")


def problem_response(
    status: int,
    code: str,
    title: str,
    detail: str | None = None,
    problems: Iterable[Problem] = (),
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": "about:blank",
        "status": status,
        "code": code,
        "title": title,
        "correlation_id": current_correlation_id(),
    }
    if detail:
        body["detail"] = detail
    errors = [problem.as_dict() for problem in problems]
    if errors:
        body["errors"] = errors
    return JSONResponse(
        body, status_code=status, media_type=PROBLEM_JSON, headers=dict(headers or {})
    )


def problems_from_validation_error(error: RequestValidationError) -> list[Problem]:
    """Turn FastAPI/Pydantic's error list into our Problem format."""
    problems = []
    for item in error.errors():
        location = [part for part in item["loc"] if part != "body"]
        field = ""
        for part in location:
            field += f"[{part}]" if isinstance(part, int) else (f".{part}" if field else str(part))
        problems.append(Problem(field or "body", item["type"], item["msg"]))
    return problems


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error(_: Request, error: ApiError) -> JSONResponse:
        return problem_response(error.status, error.code, error.title, error.detail, error.problems)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, error: RequestValidationError) -> JSONResponse:
        return problem_response(
            422,
            "invalid_request",
            "The request is not valid.",
            "Fix the fields listed in errors and send it again.",
            problems_from_validation_error(error),
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, error: StarletteHTTPException) -> JSONResponse:
        return problem_response(
            error.status_code, "http_error", str(error.detail), headers=error.headers
        )


def unexpected_error_response() -> JSONResponse:
    logger.exception("Unhandled error")
    return problem_response(
        500,
        "internal_error",
        "Something went wrong on our side.",
        "Please try again. If you sent an Idempotency-Key, reuse it so the submission cannot "
        "be duplicated. If it keeps happening, contact support and quote the correlation_id.",
    )
