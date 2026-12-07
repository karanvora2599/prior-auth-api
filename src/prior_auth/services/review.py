"""Reviewers working the queue and deciding requests."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import Select, exists, select
from sqlalchemy.orm import Session, selectinload

from prior_auth import audit
from prior_auth.clock import Clock
from prior_auth.errors import ApiError, not_found
from prior_auth.identity import Caller
from prior_auth.models import (
    PriorAuthRequest,
    ProcedureDecision,
    RequestStatus,
    TreatingRelationship,
)
from prior_auth.problems import Problem


def reviewer_treats_member(session: Session, reviewer_id: uuid.UUID, member_id: uuid.UUID) -> bool:
    return session.get(TreatingRelationship, (reviewer_id, member_id)) is not None


def _queue_for(reviewer: Caller) -> Select[tuple[PriorAuthRequest]]:
    """Pending requests this reviewer may pick up, oldest first. Requests for the reviewer's
    own patients never appear in their queue."""
    reviewer_treats_patient = exists().where(
        TreatingRelationship.reviewer_id == reviewer.id,
        TreatingRelationship.member_id == PriorAuthRequest.member_id,
    )
    return (
        select(PriorAuthRequest)
        .where(PriorAuthRequest.status == RequestStatus.PENDING, ~reviewer_treats_patient)
        .order_by(PriorAuthRequest.submitted_at, PriorAuthRequest.id)
    )


def list_queue(
    session: Session, reviewer: Caller, limit: int, offset: int
) -> list[PriorAuthRequest]:
    query = _queue_for(reviewer).options(selectinload(PriorAuthRequest.procedures))
    return list(session.scalars(query.limit(limit).offset(offset)))


def claim_next(session: Session, reviewer: Caller, clock: Clock) -> PriorAuthRequest | None:
    """Assign the oldest eligible pending request to the reviewer. None if the queue is empty.

    ``FOR UPDATE SKIP LOCKED`` lets many reviewers claim at once: each gets a different
    request, and nobody waits on a request someone else is in the middle of claiming.
    """
    query = _queue_for(reviewer).limit(1).with_for_update(skip_locked=True)
    request = session.scalar(query)
    if request is None:
        return None

    now = clock.now()
    request.status = RequestStatus.IN_REVIEW
    request.assigned_reviewer_id = reviewer.id
    request.assigned_at = now
    audit.record(session, request, reviewer, audit.Action.CLAIMED, now)
    session.commit()
    return request


@dataclass(frozen=True)
class ProcedureVerdict:
    procedure_id: uuid.UUID
    decision: ProcedureDecision
    reason: str | None


def decide(
    session: Session,
    reviewer: Caller,
    request_id: uuid.UUID,
    verdicts: Sequence[ProcedureVerdict],
    clock: Clock,
) -> PriorAuthRequest:
    """Record the reviewer's decision on every procedure of a request, all at once. Final."""
    request = session.scalar(
        select(PriorAuthRequest)
        .where(
            PriorAuthRequest.id == request_id, PriorAuthRequest.assigned_reviewer_id == reviewer.id
        )
        .options(selectinload(PriorAuthRequest.procedures))
        .with_for_update()
    )
    if request is None:
        raise not_found()
    if request.status is RequestStatus.DECIDED:
        raise ApiError(
            409,
            "already_decided",
            "This request has already been decided.",
            "Decisions are final. Appeals are handled outside this service.",
        )
    if reviewer_treats_member(session, reviewer.id, request.member_id):
        # Assignment already excludes this, but a treating relationship can be added after
        # a request was claimed.
        raise ApiError(
            403,
            "conflict_of_interest",
            "You treat this patient.",
            "Ask an admin to reassign the request to another reviewer.",
        )

    problems = _check_verdicts(request, verdicts)
    if problems:
        raise ApiError(
            422,
            "decision_rejected",
            "The decision is not complete or not valid.",
            "Fix the problems listed in errors and submit the whole decision again.",
            problems,
        )

    now = clock.now()
    verdict_for = {verdict.procedure_id: verdict for verdict in verdicts}
    for procedure in request.procedures:
        verdict = verdict_for[procedure.id]
        procedure.decision = verdict.decision
        procedure.decision_reason = verdict.reason
    request.status = RequestStatus.DECIDED
    request.decided_by = reviewer.id
    request.decided_at = now
    audit.record(
        session,
        request,
        reviewer,
        audit.Action.DECIDED,
        now,
        outcome=request.outcome,
        procedures={p.code: p.decision.value for p in request.procedures if p.decision},
    )
    session.commit()
    return request


def _check_verdicts(
    request: PriorAuthRequest, verdicts: Sequence[ProcedureVerdict]
) -> list[Problem]:
    problems: list[Problem] = []
    expected = {procedure.id for procedure in request.procedures}
    seen: set[uuid.UUID] = set()
    for index, verdict in enumerate(verdicts):
        field = f"procedures[{index}]"
        if verdict.procedure_id not in expected:
            problems.append(
                Problem(
                    f"{field}.procedure_id",
                    "unknown_procedure",
                    "This procedure is not part of the request.",
                )
            )
        elif verdict.procedure_id in seen:
            problems.append(
                Problem(
                    f"{field}.procedure_id",
                    "duplicate_procedure",
                    "Give one decision per procedure.",
                )
            )
        seen.add(verdict.procedure_id)
        if verdict.decision is ProcedureDecision.DENIED and not (verdict.reason or "").strip():
            problems.append(
                Problem(
                    f"{field}.reason", "denial_reason_required", "Give a reason for every denial."
                )
            )
    for procedure in request.procedures:
        if procedure.id not in seen:
            problems.append(
                Problem(
                    "procedures",
                    "procedure_not_decided",
                    f"Procedure {procedure.code} (id {procedure.id}) has no decision. Decide "
                    "every procedure in the request.",
                )
            )
    return problems
