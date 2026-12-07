"""Endpoints for members (patients).

Members see their requests and each procedure's decision. Clinical notes, diagnosis codes and
reviewers' reasoning are internal and are not part of these schemas at all, so they cannot
leak by accident.
"""

import uuid
from datetime import date, datetime

from fastapi import APIRouter
from pydantic import BaseModel, Field

from prior_auth.api.common import Page, PageParams, problem_responses
from prior_auth.clock import ClockDep
from prior_auth.db import DbSession
from prior_auth.identity import MemberCaller
from prior_auth.models import PriorAuthRequest, ProcedureDecision, RequestStatus
from prior_auth.services import requests as request_service


class MemberProcedureOut(BaseModel):
    code: str
    units: int
    decision: ProcedureDecision | None = Field(description="Empty until decided.")


class MemberRequestOut(BaseModel):
    id: uuid.UUID
    status: RequestStatus
    outcome: str | None
    provider_name: str
    date_of_service: date
    submitted_at: datetime
    decided_at: datetime | None
    procedures: list[MemberProcedureOut]

    @classmethod
    def from_model(cls, request: PriorAuthRequest) -> "MemberRequestOut":
        return cls(
            id=request.id,
            status=request.status,
            outcome=request.outcome,
            provider_name=request.practice.name,
            date_of_service=request.date_of_service,
            submitted_at=request.submitted_at,
            decided_at=request.decided_at,
            procedures=[
                MemberProcedureOut(code=p.code, units=p.units, decision=p.decision)
                for p in request.procedures
            ],
        )


router = APIRouter(prefix="/v1/member", tags=["Members"])


@router.get(
    "/requests",
    response_model=Page[MemberRequestOut],
    summary="List your requests",
    responses=problem_responses(401, 403),
)
def list_requests(
    caller: MemberCaller, session: DbSession, page: PageParams
) -> Page[MemberRequestOut]:
    found = request_service.list_requests(
        session, caller, request_service.RequestFilters(), page.limit, page.offset
    )
    return Page(
        items=[MemberRequestOut.from_model(r) for r in found], limit=page.limit, offset=page.offset
    )


@router.get(
    "/requests/{request_id}",
    response_model=MemberRequestOut,
    summary="Get one of your requests",
    responses=problem_responses(401, 403, 404),
)
def get_request(
    request_id: uuid.UUID, caller: MemberCaller, session: DbSession, clock: ClockDep
) -> MemberRequestOut:
    return MemberRequestOut.from_model(
        request_service.view_request(session, caller, request_id, clock)
    )
