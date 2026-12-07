"""Operations admins keeping the work moving, and support looking into submissions."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from prior_auth import audit
from prior_auth.clock import Clock
from prior_auth.errors import ApiError, not_found
from prior_auth.identity import Caller
from prior_auth.models import (
    AuditEvent,
    PriorAuthRequest,
    RequestStatus,
    Role,
    SubmissionAttempt,
    SubmissionOutcome,
    User,
)
from prior_auth.problems import Problem
from prior_auth.services.review import reviewer_treats_member


def reassign(
    session: Session,
    admin: Caller,
    request_id: uuid.UUID,
    reviewer_id: uuid.UUID,
    note: str | None,
    clock: Clock,
) -> PriorAuthRequest:
    """Hand an undecided request to a reviewer (from the queue, or from another reviewer)."""
    request = session.scalar(
        select(PriorAuthRequest).where(PriorAuthRequest.id == request_id).with_for_update()
    )
    if request is None:
        raise not_found()
    if request.status is RequestStatus.DECIDED:
        raise ApiError(409, "already_decided", "Decided requests cannot be reassigned.")

    reviewer = session.get(User, reviewer_id)
    problem = None
    if reviewer is None or reviewer.role is not Role.REVIEWER:
        problem = Problem("reviewer_id", "not_a_reviewer", "No reviewer has this ID.")
    elif reviewer.id == request.assigned_reviewer_id:
        problem = Problem(
            "reviewer_id", "already_assigned", "The request is already assigned to this reviewer."
        )
    elif reviewer_treats_member(session, reviewer.id, request.member_id):
        problem = Problem(
            "reviewer_id",
            "conflict_of_interest",
            "This reviewer treats the patient and must not review the request.",
        )
    if problem is not None:
        raise ApiError(
            422, "reassignment_rejected", "The request cannot be reassigned.", problems=[problem]
        )

    now = clock.now()
    previous_reviewer_id = request.assigned_reviewer_id
    request.status = RequestStatus.IN_REVIEW
    request.assigned_reviewer_id = reviewer_id
    request.assigned_at = now
    audit.record(
        session,
        request,
        admin,
        audit.Action.REASSIGNED,
        now,
        from_reviewer_id=str(previous_reviewer_id) if previous_reviewer_id else None,
        to_reviewer_id=str(reviewer_id),
        note=note,
    )
    session.commit()
    return request


def audit_trail(session: Session, request_id: uuid.UUID) -> list[AuditEvent]:
    if session.get(PriorAuthRequest, request_id) is None:
        raise not_found()
    return list(
        session.scalars(
            select(AuditEvent)
            .where(AuditEvent.request_id == request_id)
            .order_by(AuditEvent.occurred_at, AuditEvent.id)
        )
    )


@dataclass(frozen=True)
class AttemptFilters:
    practice_id: uuid.UUID | None = None
    correlation_id: str | None = None
    outcome: SubmissionOutcome | None = None
    received_after: datetime | None = None
    received_before: datetime | None = None


def list_submission_attempts(
    session: Session, filters: AttemptFilters, limit: int, offset: int
) -> list[SubmissionAttempt]:
    conditions = []
    if filters.practice_id is not None:
        conditions.append(SubmissionAttempt.practice_id == filters.practice_id)
    if filters.correlation_id is not None:
        conditions.append(SubmissionAttempt.correlation_id == filters.correlation_id)
    if filters.outcome is not None:
        conditions.append(SubmissionAttempt.outcome == filters.outcome)
    if filters.received_after is not None:
        conditions.append(SubmissionAttempt.received_at >= filters.received_after)
    if filters.received_before is not None:
        conditions.append(SubmissionAttempt.received_at < filters.received_before)
    return list(
        session.scalars(
            select(SubmissionAttempt)
            .where(*conditions)
            .order_by(SubmissionAttempt.received_at.desc(), SubmissionAttempt.id)
            .limit(limit)
            .offset(offset)
        )
    )


@dataclass(frozen=True)
class ReviewerWorkload:
    reviewer_id: uuid.UUID
    display_name: str
    open_requests: int


def reviewer_workload(session: Session) -> list[ReviewerWorkload]:
    """How many undecided requests each reviewer holds, including reviewers holding none."""
    rows = session.execute(
        select(User.id, User.display_name, func.count(PriorAuthRequest.id))
        .outerjoin(
            PriorAuthRequest,
            and_(
                PriorAuthRequest.assigned_reviewer_id == User.id,
                PriorAuthRequest.status == RequestStatus.IN_REVIEW,
            ),
        )
        .where(User.role == Role.REVIEWER)
        .group_by(User.id, User.display_name)
        .order_by(func.count(PriorAuthRequest.id).desc(), User.display_name)
    )
    return [ReviewerWorkload(reviewer_id, name, count) for reviewer_id, name, count in rows]
