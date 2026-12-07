"""Reading requests, with "who sees what" applied in one place."""

import uuid
from dataclasses import dataclass

from sqlalchemy import ColumnElement, Select, select, true
from sqlalchemy.orm import Session, joinedload, selectinload

from prior_auth import audit
from prior_auth.clock import Clock
from prior_auth.errors import not_found
from prior_auth.identity import Caller
from prior_auth.models import PriorAuthRequest, RequestStatus, Role


def visible_to(caller: Caller) -> ColumnElement[bool]:
    """The requests a caller may see at all. What they see *of* a request is decided by the
    response schema their router uses."""
    match caller.role:
        case Role.MEMBER:
            return PriorAuthRequest.member_id == caller.member_id
        case Role.OFFICE:
            # Practice-wide, not just the individual user's own submissions: office staff
            # cover for each other. See "Decisions" in the README.
            return PriorAuthRequest.practice_id == caller.practice_id
        case Role.REVIEWER:
            return PriorAuthRequest.assigned_reviewer_id == caller.id
        case Role.ADMIN:
            return true()


def _with_details(query: Select[tuple[PriorAuthRequest]]) -> Select[tuple[PriorAuthRequest]]:
    return query.options(
        selectinload(PriorAuthRequest.procedures),
        joinedload(PriorAuthRequest.member),
        joinedload(PriorAuthRequest.practice),
    )


@dataclass(frozen=True)
class RequestFilters:
    status: RequestStatus | None = None
    practice_id: uuid.UUID | None = None
    reviewer_id: uuid.UUID | None = None


def list_requests(
    session: Session,
    caller: Caller,
    filters: RequestFilters,
    limit: int,
    offset: int,
) -> list[PriorAuthRequest]:
    query = select(PriorAuthRequest).where(visible_to(caller))
    if filters.status is not None:
        query = query.where(PriorAuthRequest.status == filters.status)
    if filters.practice_id is not None:
        query = query.where(PriorAuthRequest.practice_id == filters.practice_id)
    if filters.reviewer_id is not None:
        query = query.where(PriorAuthRequest.assigned_reviewer_id == filters.reviewer_id)
    query = query.order_by(PriorAuthRequest.submitted_at.desc(), PriorAuthRequest.id)
    return list(session.scalars(_with_details(query).limit(limit).offset(offset)))


def find_visible_request(
    session: Session, caller: Caller, request_id: uuid.UUID
) -> PriorAuthRequest | None:
    query = select(PriorAuthRequest).where(PriorAuthRequest.id == request_id, visible_to(caller))
    return session.scalar(_with_details(query))


def view_request(
    session: Session, caller: Caller, request_id: uuid.UUID, clock: Clock
) -> PriorAuthRequest:
    """Fetch one request for display, recording that the caller looked at it."""
    request = find_visible_request(session, caller, request_id)
    if request is None:
        raise not_found()
    audit.record(session, request, caller, audit.Action.VIEWED, clock.now())
    session.commit()
    return request
