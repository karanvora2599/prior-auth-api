"""Offices submitting prior authorization requests."""

import hashlib
import json
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from prior_auth import audit
from prior_auth.clock import Clock
from prior_auth.codes import normalize_icd10, procedure_code_system
from prior_auth.correlation import current_correlation_id
from prior_auth.identity import Caller
from prior_auth.models import (
    Member,
    Practice,
    PracticePatient,
    PriorAuthRequest,
    RequestedProcedure,
    SubmissionAttempt,
    SubmissionOutcome,
)
from prior_auth.problems import Problem
from prior_auth.rules import CoveragePeriod, Submission, SubmissionFacts, check_submission


@dataclass(frozen=True)
class Accepted:
    request: PriorAuthRequest
    replayed: bool  # True if this repeats an earlier submission with the same Idempotency-Key


@dataclass(frozen=True)
class Rejected:
    problems: Sequence[Problem]


def submit_request(
    session: Session,
    caller: Caller,
    submission: Submission,
    clinical_note: str | None,
    idempotency_key: str | None,
    clock: Clock,
) -> Accepted | Rejected:
    """Validate a submission and, if it passes every rule, create the request.

    Every call is recorded as a SubmissionAttempt, including rejections, so support can see
    what happened to a submission that "didn't go through".
    """
    assert caller.practice_id is not None, "only office callers submit requests"
    now = clock.now()
    fingerprint = _fingerprint(submission, clinical_note)

    if idempotency_key is not None:
        earlier = _find_by_idempotency_key(session, caller.practice_id, idempotency_key)
        if earlier is not None:
            return _replay(session, caller, earlier, idempotency_key, fingerprint, now)

    practice = session.get_one(Practice, caller.practice_id)
    member = session.scalar(select(Member).where(Member.member_number == submission.member_number))
    problems = check_submission(submission, _gather_facts(session, practice, member, now))
    if problems:
        record_attempt(
            session, caller, now, idempotency_key, SubmissionOutcome.REJECTED, problems=problems
        )
        session.commit()
        return Rejected(problems)

    assert member is not None  # check_submission rejects unknown members
    request = PriorAuthRequest(
        id=uuid.uuid4(),
        member_id=member.id,
        practice_id=practice.id,
        submitted_by=caller.id,
        submitted_at=now,
        diagnosis_code=normalize_icd10(submission.diagnosis_code),
        date_of_service=submission.date_of_service,
        clinical_note=clinical_note,
        idempotency_key=idempotency_key,
        payload_fingerprint=fingerprint,
        procedures=[
            RequestedProcedure(
                line_number=line_number,
                code=line.code,
                code_system=procedure_code_system(line.code),
                units=line.units,
                high_units_confirmed=line.high_units_confirmed,
            )
            for line_number, line in enumerate(submission.procedures, start=1)
        ],
    )
    session.add(request)
    audit.record(session, request, caller, audit.Action.SUBMITTED, now)
    record_attempt(
        session, caller, now, idempotency_key, SubmissionOutcome.ACCEPTED, request_id=request.id
    )
    try:
        session.commit()
    except IntegrityError:
        # Another submission with the same Idempotency-Key committed first. Treat this one
        # as a retry of it.
        session.rollback()
        if idempotency_key is None:
            raise
        earlier = _find_by_idempotency_key(session, caller.practice_id, idempotency_key)
        if earlier is None:
            raise
        return _replay(session, caller, earlier, idempotency_key, fingerprint, now)
    return Accepted(request, replayed=False)


def _gather_facts(
    session: Session, practice: Practice, member: Member | None, now: datetime
) -> SubmissionFacts:
    is_patient = member is not None and (
        session.get(PracticePatient, (practice.id, member.id)) is not None
    )
    coverage = (
        [CoveragePeriod(c.starts_on, c.ends_on) for c in member.coverages]
        if member is not None and is_patient
        else []
    )
    return SubmissionFacts(
        today_at_practice=now.astimezone(ZoneInfo(practice.timezone)).date(),
        practice_timezone=practice.timezone,
        member_is_practice_patient=is_patient,
        member_coverage=coverage,
    )


def _find_by_idempotency_key(
    session: Session, practice_id: uuid.UUID, key: str
) -> PriorAuthRequest | None:
    return session.scalar(
        select(PriorAuthRequest).where(
            PriorAuthRequest.practice_id == practice_id,
            PriorAuthRequest.idempotency_key == key,
        )
    )


def _replay(
    session: Session,
    caller: Caller,
    earlier: PriorAuthRequest,
    idempotency_key: str,
    fingerprint: str,
    now: datetime,
) -> Accepted | Rejected:
    if earlier.payload_fingerprint != fingerprint:
        problems = [
            Problem(
                "Idempotency-Key",
                "idempotency_key_reused",
                f"This Idempotency-Key was already used for a different submission (request "
                f"{earlier.id}). Use a new key for a new submission.",
            )
        ]
        record_attempt(
            session, caller, now, idempotency_key, SubmissionOutcome.REJECTED, problems=problems
        )
        session.commit()
        return Rejected(problems)

    record_attempt(
        session, caller, now, idempotency_key, SubmissionOutcome.REPLAYED, request_id=earlier.id
    )
    session.commit()
    return Accepted(earlier, replayed=True)


def record_attempt(
    session: Session,
    caller: Caller,
    at: datetime,
    idempotency_key: str | None,
    outcome: SubmissionOutcome,
    request_id: uuid.UUID | None = None,
    problems: Sequence[Problem] = (),
) -> None:
    assert caller.practice_id is not None, "only office callers submit requests"
    session.add(
        SubmissionAttempt(
            received_at=at,
            correlation_id=current_correlation_id(),
            practice_id=caller.practice_id,
            submitted_by=caller.id,
            idempotency_key=idempotency_key,
            outcome=outcome,
            request_id=request_id,
            problems=[problem.as_dict() for problem in problems],
        )
    )


def _fingerprint(submission: Submission, clinical_note: str | None) -> str:
    canonical = json.dumps(
        {"submission": asdict(submission), "clinical_note": clinical_note},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()
