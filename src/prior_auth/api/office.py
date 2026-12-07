"""Endpoints for provider offices and the partner systems that act for them."""

import uuid
from collections.abc import Callable, Coroutine
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Header, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.security.utils import get_authorization_scheme_param
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from prior_auth.api.common import Page, PageParams, problem_responses
from prior_auth.clock import ClockDep
from prior_auth.db import DbSession
from prior_auth.errors import ApiError, problem_response, problems_from_validation_error
from prior_auth.identity import OfficeCaller, resolve_caller
from prior_auth.models import (
    CodeSystem,
    PriorAuthRequest,
    ProcedureDecision,
    RequestStatus,
    Role,
    SubmissionOutcome,
)
from prior_auth.rules import MAX_UNITS_WITHOUT_CONFIRMATION, ProcedureLine, Submission
from prior_auth.services import requests as request_service
from prior_auth.services import submissions

# --- Schemas ------------------------------------------------------------------------------

CodeStr = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, max_length=10)]


class ProcedureIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: CodeStr = Field(description="CPT or HCPCS Level II code.", examples=["72148"])
    units: int = Field(
        description=f"Units requested. More than {MAX_UNITS_WITHOUT_CONFIRMATION} needs "
        "high_units_confirmed.",
        examples=[1],
    )
    high_units_confirmed: bool = Field(
        False,
        description=f"Set to true to confirm a unit count above "
        f"{MAX_UNITS_WITHOUT_CONFIRMATION} is intended.",
    )


class SubmissionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    member_number: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)
    ] = Field(
        description="The member number on the patient's insurance card.",
        examples=["OXH100001"],
    )
    diagnosis_code: CodeStr = Field(
        description="ICD-10-CM code, with or without the dot.", examples=["M54.16"]
    )
    date_of_service: date = Field(
        description="Planned date of service (YYYY-MM-DD), in your practice's local time. "
        "Must be from today through one year from today.",
    )
    procedures: list[ProcedureIn] = Field(min_length=1, max_length=25)
    clinical_note: str | None = Field(
        None, max_length=20_000, description="Optional supporting clinical information."
    )

    def to_submission(self) -> Submission:
        return Submission(
            member_number=self.member_number,
            diagnosis_code=self.diagnosis_code,
            date_of_service=self.date_of_service,
            procedures=[
                ProcedureLine(p.code, p.units, p.high_units_confirmed) for p in self.procedures
            ],
        )


class OfficeProcedureOut(BaseModel):
    id: uuid.UUID
    line_number: int
    code: str
    code_system: CodeSystem
    units: int
    high_units_confirmed: bool
    decision: ProcedureDecision | None
    denial_reason: str | None = Field(
        description="Why the procedure was denied. Present only for denied procedures."
    )


class OfficeRequestOut(BaseModel):
    id: uuid.UUID
    status: RequestStatus
    outcome: str | None = Field(description="Once decided: approved, denied or partially_approved.")
    member_number: str
    patient_name: str
    diagnosis_code: str
    date_of_service: date
    clinical_note: str | None
    submitted_at: datetime
    submitted_by: uuid.UUID
    decided_at: datetime | None
    procedures: list[OfficeProcedureOut]

    @classmethod
    def from_model(cls, request: PriorAuthRequest) -> "OfficeRequestOut":
        return cls(
            id=request.id,
            status=request.status,
            outcome=request.outcome,
            member_number=request.member.member_number,
            patient_name=f"{request.member.first_name} {request.member.last_name}",
            diagnosis_code=request.diagnosis_code,
            date_of_service=request.date_of_service,
            clinical_note=request.clinical_note,
            submitted_at=request.submitted_at,
            submitted_by=request.submitted_by,
            decided_at=request.decided_at,
            procedures=[
                OfficeProcedureOut(
                    id=p.id,
                    line_number=p.line_number,
                    code=p.code,
                    code_system=p.code_system,
                    units=p.units,
                    high_units_confirmed=p.high_units_confirmed,
                    decision=p.decision,
                    # Reviewers' notes on approvals stay internal; denial reasons go to the
                    # office so it can act on them.
                    denial_reason=(
                        p.decision_reason if p.decision is ProcedureDecision.DENIED else None
                    ),
                )
                for p in request.procedures
            ],
        )


# --- Recording submissions that fail schema validation ------------------------------------


class SubmissionAttemptRoute(APIRoute):
    """Records submissions rejected for malformed input (wrong types, missing fields).

    Those are rejected by FastAPI before our endpoint runs, so without this they would leave
    no trace for support to find.
    """

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def handle_and_record(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError as error:
                await run_in_threadpool(_record_malformed_submission, request, error)
                raise

        return handle_and_record


def _record_malformed_submission(request: Request, error: RequestValidationError) -> None:
    app = request.app
    scheme, token = get_authorization_scheme_param(request.headers.get("Authorization"))
    with app.state.session_factory() as session:
        try:
            caller = resolve_caller(
                session, app.state.settings, token if scheme.lower() == "bearer" else None
            )
        except ApiError:
            return  # unauthenticated: nothing to attribute the attempt to
        if caller.role is not Role.OFFICE:
            return
        submissions.record_attempt(
            session,
            caller,
            app.state.clock.now(),
            request.headers.get("Idempotency-Key"),
            SubmissionOutcome.REJECTED,
            problems=problems_from_validation_error(error),
        )
        session.commit()


# --- Routes -------------------------------------------------------------------------------

router = APIRouter(prefix="/v1/office", tags=["Provider offices"])
submission_router = APIRouter(
    prefix="/v1/office", tags=["Provider offices"], route_class=SubmissionAttemptRoute
)


@submission_router.post(
    "/requests",
    status_code=201,
    response_model=OfficeRequestOut,
    responses={
        200: {
            "model": OfficeRequestOut,
            "description": "A retry of an earlier submission with the same Idempotency-Key "
            "and body. Returns the request created the first time.",
        },
        **problem_responses(401, 403, 422),
    },
    summary="Submit a prior authorization request",
)
def submit_request(
    body: SubmissionIn,
    caller: OfficeCaller,
    session: DbSession,
    clock: ClockDep,
    idempotency_key: Annotated[
        str | None,
        Header(
            alias="Idempotency-Key",
            max_length=200,
            description="A unique value per submission (e.g. a UUID). If a response is lost, "
            "retry with the same key and body: you get the original request back "
            "instead of a duplicate.",
        ),
    ] = None,
) -> Response:
    """Submit a request for one or more procedures for a patient of your practice.

    If anything is wrong, the response is a 422 listing **every** problem found, each with
    the field to fix and how to fix it.
    """
    result = submissions.submit_request(
        session, caller, body.to_submission(), body.clinical_note, idempotency_key, clock
    )

    if isinstance(result, submissions.Rejected):
        return problem_response(
            422,
            "submission_rejected",
            "The submission was not accepted.",
            "Fix every problem listed in errors, then submit again.",
            result.problems,
        )

    payload = OfficeRequestOut.from_model(result.request).model_dump(mode="json")
    headers = {"Location": f"/v1/office/requests/{result.request.id}"}
    if result.replayed:
        headers["Idempotent-Replayed"] = "true"
        return JSONResponse(payload, status_code=200, headers=headers)
    return JSONResponse(payload, status_code=201, headers=headers)


@router.get(
    "/requests",
    response_model=Page[OfficeRequestOut],
    summary="List your practice's requests",
    responses=problem_responses(401, 403),
)
def list_requests(
    caller: OfficeCaller,
    session: DbSession,
    page: PageParams,
    status: RequestStatus | None = None,
) -> Page[OfficeRequestOut]:
    """Requests submitted by anyone at your practice, newest first."""
    filters = request_service.RequestFilters(status=status)
    found = request_service.list_requests(session, caller, filters, page.limit, page.offset)
    return Page(
        items=[OfficeRequestOut.from_model(r) for r in found], limit=page.limit, offset=page.offset
    )


@router.get(
    "/requests/{request_id}",
    response_model=OfficeRequestOut,
    summary="Get one of your practice's requests",
    responses=problem_responses(401, 403, 404),
)
def get_request(
    request_id: uuid.UUID, caller: OfficeCaller, session: DbSession, clock: ClockDep
) -> OfficeRequestOut:
    """Poll this to see a request's status and, once decided, each procedure's decision."""
    return OfficeRequestOut.from_model(
        request_service.view_request(session, caller, request_id, clock)
    )
