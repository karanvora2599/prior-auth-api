"""Endpoints for operations admins (and support, who use the same access)."""

import uuid
from datetime import date, datetime
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from prior_auth.api.common import Page, PageParams, problem_responses
from prior_auth.api.reviewer import PatientOut, ReviewerProcedureOut
from prior_auth.clock import ClockDep
from prior_auth.db import DbSession
from prior_auth.identity import AdminCaller
from prior_auth.models import (
    PriorAuthRequest,
    RequestStatus,
    Role,
    SubmissionOutcome,
)
from prior_auth.services import admin
from prior_auth.services import requests as request_service

# --- Schemas ------------------------------------------------------------------------------


class AdminRequestOut(BaseModel):
    id: uuid.UUID
    status: RequestStatus
    outcome: str | None
    patient: PatientOut
    practice_id: uuid.UUID
    practice_name: str
    diagnosis_code: str
    date_of_service: date
    clinical_note: str | None
    submitted_by: uuid.UUID
    submitted_at: datetime
    idempotency_key: str | None
    assigned_reviewer_id: uuid.UUID | None
    assigned_at: datetime | None
    decided_by: uuid.UUID | None
    decided_at: datetime | None
    procedures: list[ReviewerProcedureOut]

    @classmethod
    def from_model(cls, request: PriorAuthRequest) -> "AdminRequestOut":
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
            practice_id=request.practice_id,
            practice_name=request.practice.name,
            diagnosis_code=request.diagnosis_code,
            date_of_service=request.date_of_service,
            clinical_note=request.clinical_note,
            submitted_by=request.submitted_by,
            submitted_at=request.submitted_at,
            idempotency_key=request.idempotency_key,
            assigned_reviewer_id=request.assigned_reviewer_id,
            assigned_at=request.assigned_at,
            decided_by=request.decided_by,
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


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    occurred_at: datetime
    action: str
    actor_id: uuid.UUID
    actor_role: Role
    correlation_id: str
    details: dict[str, Any]


class ReassignIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewer_id: uuid.UUID
    note: str | None = Field(None, max_length=1_000, description="Why, for the audit trail.")


class SubmissionAttemptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    received_at: datetime
    correlation_id: str
    practice_id: uuid.UUID
    submitted_by: uuid.UUID
    idempotency_key: str | None
    outcome: SubmissionOutcome
    request_id: uuid.UUID | None
    problems: list[dict[str, str]]


class ReviewerWorkloadOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    reviewer_id: uuid.UUID
    display_name: str
    open_requests: int


# --- Routes -------------------------------------------------------------------------------

router = APIRouter(prefix="/v1/admin", tags=["Operations admins"])


@router.get(
    "/requests",
    response_model=Page[AdminRequestOut],
    summary="List all requests",
    responses=problem_responses(401, 403),
)
def list_requests(
    caller: AdminCaller,
    session: DbSession,
    page: PageParams,
    status: RequestStatus | None = None,
    practice_id: uuid.UUID | None = None,
    reviewer_id: uuid.UUID | None = None,
) -> Page[AdminRequestOut]:
    filters = request_service.RequestFilters(
        status=status, practice_id=practice_id, reviewer_id=reviewer_id
    )
    found = request_service.list_requests(session, caller, filters, page.limit, page.offset)
    return Page(
        items=[AdminRequestOut.from_model(r) for r in found], limit=page.limit, offset=page.offset
    )


@router.get(
    "/requests/{request_id}",
    response_model=AdminRequestOut,
    summary="Get a request",
    responses=problem_responses(401, 403, 404),
)
def get_request(
    request_id: uuid.UUID, caller: AdminCaller, session: DbSession, clock: ClockDep
) -> AdminRequestOut:
    return AdminRequestOut.from_model(
        request_service.view_request(session, caller, request_id, clock)
    )


@router.get(
    "/requests/{request_id}/audit-events",
    response_model=list[AuditEventOut],
    summary="A request's full history",
    responses=problem_responses(401, 403, 404),
)
def get_audit_trail(
    request_id: uuid.UUID, caller: AdminCaller, session: DbSession
) -> list[AuditEventOut]:
    """Every step taken on the request, oldest first: who did what, and when."""
    return [AuditEventOut.model_validate(e) for e in admin.audit_trail(session, request_id)]


@router.post(
    "/requests/{request_id}/reassign",
    response_model=AdminRequestOut,
    summary="Hand a request to a reviewer",
    responses=problem_responses(401, 403, 404, 409, 422),
)
def reassign(
    request_id: uuid.UUID,
    body: ReassignIn,
    caller: AdminCaller,
    session: DbSession,
    clock: ClockDep,
) -> AdminRequestOut:
    """Assign an undecided request (queued or with another reviewer) to a reviewer who does
    not treat the patient."""
    admin.reassign(session, caller, request_id, body.reviewer_id, body.note, clock)
    detailed = request_service.find_visible_request(session, caller, request_id)
    assert detailed is not None
    return AdminRequestOut.from_model(detailed)


@router.get(
    "/submission-attempts",
    response_model=Page[SubmissionAttemptOut],
    summary="Look up submission attempts",
    responses=problem_responses(401, 403),
)
def list_submission_attempts(
    caller: AdminCaller,
    session: DbSession,
    page: PageParams,
    practice_id: uuid.UUID | None = None,
    correlation_id: str | None = None,
    outcome: SubmissionOutcome | None = None,
    received_after: datetime | None = None,
    received_before: datetime | None = None,
) -> Page[SubmissionAttemptOut]:
    """For support: every submission an office made, accepted or rejected, newest first.
    Rejected attempts list exactly what was wrong."""
    filters = admin.AttemptFilters(
        practice_id=practice_id,
        correlation_id=correlation_id,
        outcome=outcome,
        received_after=received_after,
        received_before=received_before,
    )
    found = admin.list_submission_attempts(session, filters, page.limit, page.offset)
    return Page(
        items=[SubmissionAttemptOut.model_validate(a) for a in found],
        limit=page.limit,
        offset=page.offset,
    )


@router.get(
    "/reviewer-workload",
    response_model=list[ReviewerWorkloadOut],
    summary="Open requests per reviewer",
    responses=problem_responses(401, 403),
)
def reviewer_workload(caller: AdminCaller, session: DbSession) -> list[ReviewerWorkloadOut]:
    return [ReviewerWorkloadOut.model_validate(w) for w in admin.reviewer_workload(session)]
