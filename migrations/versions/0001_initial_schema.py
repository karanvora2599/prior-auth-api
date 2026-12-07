"""Initial schema.

Revision ID: 0001
Revises:
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def enum(name: str, *values: str) -> postgresql.ENUM:
    # create_type=False: each type is created once, explicitly, in upgrade().
    return postgresql.ENUM(*values, name=name, create_type=False)


user_role = enum("user_role", "member", "office", "reviewer", "admin")
request_status = enum("request_status", "pending", "in_review", "decided")
procedure_decision = enum("procedure_decision", "approved", "denied")
code_system = enum("code_system", "CPT", "HCPCS")
submission_outcome = enum("submission_outcome", "accepted", "rejected", "replayed")


def upgrade() -> None:
    bind = op.get_bind()
    for enum_type in (
        user_role,
        request_status,
        procedure_decision,
        code_system,
        submission_outcome,
    ):
        enum_type.create(bind)

    # --- Reference data -------------------------------------------------------------------

    op.create_table(
        "practices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.CheckConstraint("pg_catalog.length(timezone) > 0", name="timezone_present"),
    )

    op.create_table(
        "members",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("member_number", sa.String(32), nullable=False, unique=True),
        sa.Column("first_name", sa.String(100), nullable=False),
        sa.Column("last_name", sa.String(100), nullable=False),
        sa.Column("date_of_birth", sa.Date(), nullable=False),
    )

    op.create_table(
        "coverages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("member_id", sa.Uuid(), sa.ForeignKey("members.id"), nullable=False, index=True),
        sa.Column("plan_name", sa.String(200), nullable=False),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date()),
        sa.CheckConstraint("ends_on IS NULL OR ends_on >= starts_on", name="period_in_order"),
    )

    op.create_table(
        "practice_patients",
        sa.Column("practice_id", sa.Uuid(), sa.ForeignKey("practices.id"), primary_key=True),
        sa.Column("member_id", sa.Uuid(), sa.ForeignKey("members.id"), primary_key=True),
    )

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("role", user_role, nullable=False),
        sa.Column("display_name", sa.String(200), nullable=False),
        sa.Column("practice_id", sa.Uuid(), sa.ForeignKey("practices.id")),
        sa.Column("member_id", sa.Uuid(), sa.ForeignKey("members.id")),
        # Office staff always act for exactly one practice; nobody else does.
        sa.CheckConstraint(
            "(role = 'office') = (practice_id IS NOT NULL)", name="practice_iff_office"
        ),
        # Member users always map to exactly one member record; nobody else does.
        sa.CheckConstraint(
            "(role = 'member') = (member_id IS NOT NULL)", name="member_iff_member_role"
        ),
    )

    op.create_table(
        "treating_relationships",
        sa.Column("reviewer_id", sa.Uuid(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("member_id", sa.Uuid(), sa.ForeignKey("members.id"), primary_key=True),
    )

    # --- Requests -------------------------------------------------------------------------

    op.create_table(
        "prior_auth_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("member_id", sa.Uuid(), sa.ForeignKey("members.id"), nullable=False, index=True),
        sa.Column(
            "practice_id", sa.Uuid(), sa.ForeignKey("practices.id"), nullable=False, index=True
        ),
        sa.Column("submitted_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("diagnosis_code", sa.String(8), nullable=False),
        sa.Column("date_of_service", sa.Date(), nullable=False),
        sa.Column("clinical_note", sa.Text()),
        sa.Column("status", request_status, nullable=False),
        sa.Column("assigned_reviewer_id", sa.Uuid(), sa.ForeignKey("users.id"), index=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True)),
        sa.Column("decided_by", sa.Uuid(), sa.ForeignKey("users.id")),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("idempotency_key", sa.String(200)),
        sa.Column("payload_fingerprint", sa.String(64), nullable=False),
        sa.UniqueConstraint("practice_id", "idempotency_key"),
        # A request being reviewed or decided always has a named reviewer.
        sa.CheckConstraint(
            "status = 'pending' OR (assigned_reviewer_id IS NOT NULL AND assigned_at IS NOT NULL)",
            name="assigned_when_in_review",
        ),
        # The audit finding: a decision must always record who made it and when.
        sa.CheckConstraint(
            "(status = 'decided') = (decided_by IS NOT NULL AND decided_at IS NOT NULL)",
            name="decider_recorded_iff_decided",
        ),
    )
    # The reviewer queue reads pending requests oldest first.
    op.create_index(
        "ix_prior_auth_requests_pending_queue",
        "prior_auth_requests",
        ["submitted_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        "requested_procedures",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), sa.ForeignKey("prior_auth_requests.id"), nullable=False),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(5), nullable=False),
        sa.Column("code_system", code_system, nullable=False),
        sa.Column("units", sa.Integer(), nullable=False),
        sa.Column("high_units_confirmed", sa.Boolean(), nullable=False),
        sa.Column("decision", procedure_decision),
        sa.Column("decision_reason", sa.Text()),
        sa.UniqueConstraint("request_id", "line_number"),
        sa.UniqueConstraint("request_id", "code"),
        sa.CheckConstraint("units > 0", name="units_positive"),
        # coalesce matters: a CHECK passes when its expression is NULL, so without it a
        # NULL reason would slip through.
        sa.CheckConstraint(
            "decision IS DISTINCT FROM 'denied' OR coalesce(btrim(decision_reason), '') <> ''",
            name="denial_has_reason",
        ),
    )

    # --- Traceability ---------------------------------------------------------------------

    op.create_table(
        "audit_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "request_id",
            sa.Uuid(),
            sa.ForeignKey("prior_auth_requests.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("actor_role", user_role, nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("correlation_id", sa.String(64), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False),
    )

    op.create_table(
        "submission_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("correlation_id", sa.String(64), nullable=False, index=True),
        sa.Column(
            "practice_id", sa.Uuid(), sa.ForeignKey("practices.id"), nullable=False, index=True
        ),
        sa.Column("submitted_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("idempotency_key", sa.String(200)),
        sa.Column("outcome", submission_outcome, nullable=False),
        sa.Column("request_id", sa.Uuid(), sa.ForeignKey("prior_auth_requests.id")),
        sa.Column("problems", postgresql.JSONB(), nullable=False),
        sa.CheckConstraint(
            "(outcome = 'rejected') = (request_id IS NULL)", name="request_iff_not_rejected"
        ),
    )

    # --- Rules the database enforces on its own ------------------------------------------

    # Audit history is append-only. (TRUNCATE is not covered, so the test suite can reset
    # tables; in production the application's database role should not be granted it.)
    op.execute("""
        CREATE FUNCTION forbid_audit_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_events is append-only';
        END;
        $$;
        CREATE TRIGGER audit_events_append_only
            BEFORE UPDATE OR DELETE ON audit_events
            FOR EACH ROW EXECUTE FUNCTION forbid_audit_change();
    """)

    # Decisions are final: once a request is decided, neither it nor its procedures change.
    op.execute("""
        CREATE FUNCTION forbid_change_to_decided_request() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'prior auth request % is decided and cannot change', OLD.id;
        END;
        $$;
        CREATE TRIGGER decided_requests_are_final
            BEFORE UPDATE OR DELETE ON prior_auth_requests
            FOR EACH ROW WHEN (OLD.status = 'decided')
            EXECUTE FUNCTION forbid_change_to_decided_request();

        CREATE FUNCTION forbid_change_to_decided_procedure() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'procedure % is decided and cannot change', OLD.id;
        END;
        $$;
        CREATE TRIGGER decided_procedures_are_final
            BEFORE UPDATE OR DELETE ON requested_procedures
            FOR EACH ROW WHEN (OLD.decision IS NOT NULL)
            EXECUTE FUNCTION forbid_change_to_decided_procedure();
    """)


def downgrade() -> None:
    for table in (
        "submission_attempts",
        "audit_events",
        "requested_procedures",
        "prior_auth_requests",
        "treating_relationships",
        "users",
        "practice_patients",
        "coverages",
        "members",
        "practices",
    ):
        op.drop_table(table)
    op.execute("""
        DROP FUNCTION forbid_audit_change();
        DROP FUNCTION forbid_change_to_decided_request();
        DROP FUNCTION forbid_change_to_decided_procedure();
    """)
    bind = op.get_bind()
    for enum_type in (
        submission_outcome,
        code_system,
        procedure_decision,
        request_status,
        user_role,
    ):
        enum_type.drop(bind)
