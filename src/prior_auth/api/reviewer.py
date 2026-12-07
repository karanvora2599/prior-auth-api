"""Endpoints for reviewers (nurses and physicians)."""

import uuid
from datetime import date, datetime

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field

from prior_auth.api.common import Page, PageParams, problem_responses
from prior_auth.clock import ClockDep
from prior_auth.db import DbSession
from prior_auth.identity import ReviewerCaller
from prior_auth.models import CodeSystem, PriorAuthRequest, ProcedureDecision, RequestStatus
from prior_auth.services import requests as request_service
from prior_auth.services import review

# --- Schemas ------------------------------------------------------------------------------


class ReviewerProcedureOut(BaseModel):
    id: uuid.UUID = Field(description="Use this as procedure_id when deciding.")
    line_number: int
    code: str
    code_system: CodeSystem
    units: int
    high_units_confirmed: bool
    decision: ProcedureDecision | None
    reason: str | None


class PatientOut(BaseModel):
    member_number: str
    name: str
    date_of_birth: date


class ReviewerRequestOut(BaseModel):
    id: uuid.UUID
    status: RequestStatus
    outcome: str | None
    patient: PatientOut
    practice_name: str
    diagnosis_code: str
    date_of_service: date
    clinical_note: str | None
    submitted_at: datetime
    assigned_at: datetime | None
    decided_at: datetime | None
    procedures: list[ReviewerProcedureOut]

    @classmethod
    def from_model(cls, request: PriorAuthRequest) -> "ReviewerRequestOut":
        member = request.member
        return cls(
            id=request.id,
            status=request.status,
            outcome=request.outcome,
            patient=PatientOut(
                member_number=member.member_number,
                name=f"{member.first_name} {member.last_name}",
                date_of_birth=member.date_of_birth,
            ),
            practice_name=request.practice.name,
            diagnosis_code=request.diagnosis_code,
            date_of_service=request.date_of_service,
            clinical_note=request.clinical_note,
            submitted_at=request.submitted_at,
            assigned_at=request.assigned_at,
            decided_at=request.decided_at,
            procedures=[
                ReviewerProcedureOut(
                    id=p.id,
                    line_number=p.line_number,
                    code=p.code,
                    code_system=p.code_system,
                    units=p.units,
                    high_units_confirmed=p.high_units_confirmed,
                    decision=p.decision,
                    reason=p.decision_reason,
                )
                for p in request.procedures
            ],
        )


class QueueItemOut(BaseModel):
    """Just enough to see what's waiting; claim a request to see its details."""

    id: uuid.UUID
    submitted_at: datetime
    date_of_service: date
    procedure_codes: list[str]


class VerdictIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    procedure_id: uuid.UUID
    decision: ProcedureDecision
    reason: str | None = Field(
        None, max_length=5_000, description="Required when denying. Never shown to members."
    )


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    procedures: list[VerdictIn] = Field(
        min_length=1, description="One verdict for every procedure in the request."
    )


# --- Routes -------------------------------------------------------------------------------

router = APIRouter(prefix="/v1/reviewer", tags=["Reviewers"])


@router.get(
    "/queue",
    response_model=Page[QueueItemOut],
    summary="See the queue",
    responses=problem_responses(401, 403),
)
def list_queue(caller: ReviewerCaller, session: DbSession, page: PageParams) -> Page[QueueItemOut]:
    """Pending requests you could pick up, oldest first. Requests for your own patients are
    left out."""
    found = review.list_queue(session, caller, page.limit, page.offset)
    items = [
        QueueItemOut(
            id=r.id,
            submitted_at=r.submitted_at,
            date_of_service=r.date_of_service,
            procedure_codes=[p.code for p in r.procedures],
        )
        for r in found
    ]
    return Page(items=items, limit=page.limit, offset=page.offset)


@router.post(
    "/queue/claim",
    response_model=ReviewerRequestOut,
    responses={204: {"description": "The queue is empty."}, **problem_responses(401, 403)},
    summary="Pick up the next request",
)
def claim_next(
    caller: ReviewerCaller, session: DbSession, clock: ClockDep
) -> ReviewerRequestOut | Response:
    """Assigns the oldest request you are eligible for to you. It stays yours until you
    decide it or an admin reassigns it."""
    claimed = review.claim_next(session, caller, clock)
    if claimed is None:
        return Response(status_code=204)
    detailed = request_service.find_visible_request(session, caller, claimed.id)
    assert detailed is not None
    return ReviewerRequestOut.from_model(detailed)


@router.get(
    "/requests",
    response_model=Page[ReviewerRequestOut],
    summary="List requests assigned to you",
    responses=problem_responses(401, 403),
)
def list_my_requests(
    caller: ReviewerCaller,
    session: DbSession,
    page: PageParams,
    status: RequestStatus | None = None,
) -> Page[ReviewerRequestOut]:
    filters = request_service.RequestFilters(status=status)
    found = request_service.list_requests(session, caller, filters, page.limit, page.offset)
    return Page(
        items=[ReviewerRequestOut.from_model(r) for r in found],
        limit=page.limit,
        offset=page.offset,
    )


@router.get(
    "/requests/{request_id}",
    response_model=ReviewerRequestOut,
    summary="Get a request assigned to you",
    responses=problem_responses(401, 403, 404),
)
def get_request(
    request_id: uuid.UUID, caller: ReviewerCaller, session: DbSession, clock: ClockDep
) -> ReviewerRequestOut:
    return ReviewerRequestOut.from_model(
        request_service.view_request(session, caller, request_id, clock)
    )


@router.post(
    "/requests/{request_id}/decision",
    response_model=ReviewerRequestOut,
    summary="Decide a request",
    responses=problem_responses(401, 403, 404, 409, 422),
)
def decide(
    request_id: uuid.UUID,
    body: DecisionIn,
    caller: ReviewerCaller,
    session: DbSession,
    clock: ClockDep,
) -> ReviewerRequestOut:
    """Approve or deny every procedure in the request, in one call. Every denial needs a
    reason. Decisions are final."""
    verdicts = [
        review.ProcedureVerdict(v.procedure_id, v.decision, v.reason) for v in body.procedures
    ]
    review.decide(session, caller, request_id, verdicts, clock)
    detailed = request_service.find_visible_request(session, caller, request_id)
    assert detailed is not None
    return ReviewerRequestOut.from_model(detailed)
