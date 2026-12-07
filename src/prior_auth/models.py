"""Database tables.

The schema itself is created by the Alembic migrations in ``migrations/``; these classes map
onto it. Several rules are enforced by PostgreSQL rather than only in Python (see the
migration for the check constraints and triggers), so a bug in application code cannot
produce, for example, a decided request with no record of who decided it.
"""

import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


def pg_enum(enum_cls: type[StrEnum], name: str) -> SAEnum:
    """Store a Python enum as a PostgreSQL enum, using its values (not its member names)."""
    return SAEnum(
        enum_cls,
        name=name,
        values_callable=lambda members: [member.value for member in members],
    )


class Role(StrEnum):
    MEMBER = "member"
    OFFICE = "office"
    REVIEWER = "reviewer"
    ADMIN = "admin"


class RequestStatus(StrEnum):
    PENDING = "pending"  # submitted, waiting in the queue
    IN_REVIEW = "in_review"  # assigned to a reviewer
    DECIDED = "decided"  # every procedure approved or denied; final


class ProcedureDecision(StrEnum):
    APPROVED = "approved"
    DENIED = "denied"


class CodeSystem(StrEnum):
    CPT = "CPT"
    HCPCS = "HCPCS"


class SubmissionOutcome(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    REPLAYED = "replayed"  # same Idempotency-Key and body as an earlier accepted submission


# --- Reference data (seeded; no endpoints manage it) -------------------------------------


class Practice(Base):
    __tablename__ = "practices"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    # IANA zone such as "Pacific/Honolulu". Dates of service are checked against the
    # practice's local calendar date, not the server's.
    timezone: Mapped[str] = mapped_column(String(64))


class Member(Base):
    __tablename__ = "members"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    member_number: Mapped[str] = mapped_column(String(32), unique=True)
    first_name: Mapped[str] = mapped_column(String(100))
    last_name: Mapped[str] = mapped_column(String(100))
    date_of_birth: Mapped[date] = mapped_column(Date)

    coverages: Mapped[list["Coverage"]] = relationship(back_populates="member")


class Coverage(Base):
    __tablename__ = "coverages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    member_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("members.id"), index=True)
    plan_name: Mapped[str] = mapped_column(String(200))
    starts_on: Mapped[date] = mapped_column(Date)
    ends_on: Mapped[date | None] = mapped_column(Date)  # inclusive; null means open-ended

    member: Mapped[Member] = relationship(back_populates="coverages")


class PracticePatient(Base):
    """A member who is a patient of a practice. Offices may only submit for these members."""

    __tablename__ = "practice_patients"

    practice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("practices.id"), primary_key=True)
    member_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("members.id"), primary_key=True)


class User(Base):
    """Anyone who calls the API. The token's subject is a user id; the role comes with it."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    role: Mapped[Role] = mapped_column(pg_enum(Role, "user_role"))
    display_name: Mapped[str] = mapped_column(String(200))
    # Set for office staff only: the practice they act for.
    practice_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("practices.id"))
    # Set for members only: the member record they are.
    member_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("members.id"))


class TreatingRelationship(Base):
    """A reviewer (usually a physician who also practices) who treats a member.

    Such a reviewer must never review that member's requests.
    """

    __tablename__ = "treating_relationships"

    reviewer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    member_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("members.id"), primary_key=True)


# --- Prior authorization requests ---------------------------------------------------------


class PriorAuthRequest(Base):
    __tablename__ = "prior_auth_requests"
    __table_args__ = (
        UniqueConstraint("practice_id", "idempotency_key"),
        # The reviewer queue reads pending requests oldest first.
        Index(
            "ix_prior_auth_requests_pending_queue",
            "submitted_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    member_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("members.id"), index=True)
    practice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("practices.id"), index=True)
    submitted_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    diagnosis_code: Mapped[str] = mapped_column(String(8))
    date_of_service: Mapped[date] = mapped_column(Date)
    clinical_note: Mapped[str | None] = mapped_column(Text)

    status: Mapped[RequestStatus] = mapped_column(
        pg_enum(RequestStatus, "request_status"), default=RequestStatus.PENDING
    )
    assigned_reviewer_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), index=True
    )
    assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Lets partner systems retry a submission safely; see services/submissions.py.
    idempotency_key: Mapped[str | None] = mapped_column(String(200))
    payload_fingerprint: Mapped[str] = mapped_column(String(64))

    procedures: Mapped[list["RequestedProcedure"]] = relationship(
        back_populates="request",
        order_by="RequestedProcedure.line_number",
        cascade="all, delete-orphan",
    )
    member: Mapped[Member] = relationship()
    practice: Mapped[Practice] = relationship()

    @property
    def outcome(self) -> str | None:
        """Summary of the per-procedure decisions, once the request is decided."""
        if self.status is not RequestStatus.DECIDED:
            return None
        decisions = {procedure.decision for procedure in self.procedures}
        if decisions == {ProcedureDecision.APPROVED}:
            return "approved"
        if decisions == {ProcedureDecision.DENIED}:
            return "denied"
        return "partially_approved"


class RequestedProcedure(Base):
    __tablename__ = "requested_procedures"
    __table_args__ = (
        UniqueConstraint("request_id", "line_number"),
        UniqueConstraint("request_id", "code"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    request_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prior_auth_requests.id"))
    line_number: Mapped[int] = mapped_column(Integer)  # 1-based, in the order submitted
    code: Mapped[str] = mapped_column(String(5))
    code_system: Mapped[CodeSystem] = mapped_column(pg_enum(CodeSystem, "code_system"))
    units: Mapped[int] = mapped_column(Integer)
    # The office confirmed a unit count above the usual limit was intended.
    high_units_confirmed: Mapped[bool] = mapped_column(default=False)

    decision: Mapped[ProcedureDecision | None] = mapped_column(
        pg_enum(ProcedureDecision, "procedure_decision")
    )
    # Reviewer's reasoning. Required for denials. Internal: never shown to members.
    decision_reason: Mapped[str | None] = mapped_column(Text)

    request: Mapped[PriorAuthRequest] = relationship(back_populates="procedures")


# --- Traceability -------------------------------------------------------------------------


class AuditEvent(Base):
    """One step in a request's history: who did what, and when. Append-only (see migration)."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    request_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prior_auth_requests.id"), index=True)
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    actor_role: Mapped[Role] = mapped_column(pg_enum(Role, "user_role"))
    action: Mapped[str] = mapped_column(String(64))
    correlation_id: Mapped[str] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    # Declared so SQLAlchemy inserts a new request before the events that refer to it.
    request: Mapped[PriorAuthRequest] = relationship()


class SubmissionAttempt(Base):
    """Every submission an office makes, accepted or not, so support can answer
    "my submission didn't go through". Stores what was wrong, not the clinical payload."""

    __tablename__ = "submission_attempts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    correlation_id: Mapped[str] = mapped_column(String(64), index=True)
    practice_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("practices.id"), index=True)
    submitted_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    idempotency_key: Mapped[str | None] = mapped_column(String(200))
    outcome: Mapped[SubmissionOutcome] = mapped_column(
        pg_enum(SubmissionOutcome, "submission_outcome")
    )
    request_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("prior_auth_requests.id"))
    problems: Mapped[list[dict[str, str]]] = mapped_column(JSONB, default=list)

    # Declared so SQLAlchemy inserts a new request before the attempt that refers to it.
    request: Mapped[PriorAuthRequest | None] = relationship()
