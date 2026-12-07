"""Audit trail, support lookups, and the rules PostgreSQL enforces by itself."""

from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from prior_auth.models import AuditEvent, PriorAuthRequest, RequestedProcedure, RequestStatus
from prior_auth.seed import USERS_BY_HANDLE
from tests.helpers import DANIEL, TOM, submission, submit


def test_every_step_of_a_request_is_traceable(client, auth, clock):
    submitted = submit(client, auth("office-hawaii"), member_number=DANIEL)
    clock.current += timedelta(minutes=10)
    claimed = client.post("/v1/reviewer/queue/claim", headers=auth("reviewer-rivera")).json()
    clock.current += timedelta(minutes=10)
    client.post(
        f"/v1/admin/requests/{claimed['id']}/reassign",
        headers=auth("admin-chen"),
        json={"reviewer_id": str(USERS_BY_HANDLE["reviewer-okafor"].id), "note": "Rivera on leave"},
    )
    clock.current += timedelta(minutes=10)
    decision = client.post(
        f"/v1/reviewer/requests/{claimed['id']}/decision",
        headers=auth("reviewer-okafor"),
        json={
            "procedures": [{"procedure_id": claimed["procedures"][0]["id"], "decision": "approved"}]
        },
    )

    trail = client.get(
        f"/v1/admin/requests/{submitted['id']}/audit-events", headers=auth("admin-chen")
    ).json()

    steps = [(e["action"], e["actor_role"], e["actor_id"]) for e in trail]
    assert steps == [
        ("request.submitted", "office", str(USERS_BY_HANDLE["office-hawaii"].id)),
        ("request.claimed", "reviewer", str(USERS_BY_HANDLE["reviewer-rivera"].id)),
        ("request.reassigned", "admin", str(USERS_BY_HANDLE["admin-chen"].id)),
        ("request.decided", "reviewer", str(USERS_BY_HANDLE["reviewer-okafor"].id)),
    ]
    assert trail[2]["details"]["note"] == "Rivera on leave"
    assert trail[3]["details"] == {"outcome": "approved", "procedures": {"72148": "approved"}}
    assert trail[3]["correlation_id"] == decision.headers["X-Request-ID"]
    assert [e["occurred_at"][11:16] for e in trail] == ["05:00", "05:10", "05:20", "05:30"]


def test_reading_a_request_is_recorded(client, auth, db):
    submitted = submit(client, auth("office-hawaii"), member_number=DANIEL)
    client.get(f"/v1/member/requests/{submitted['id']}", headers=auth("member-daniel"))

    viewed = db.scalars(select(AuditEvent).where(AuditEvent.action == "request.viewed")).one()
    assert viewed.actor_id == USERS_BY_HANDLE["member-daniel"].id


def test_support_can_find_a_submission_that_didnt_go_through(client, auth):
    rejected = client.post(
        "/v1/office/requests", headers=auth("office-maine"), json=submission(member_number=TOM)
    )

    found = client.get(
        "/v1/admin/submission-attempts",
        headers=auth("admin-chen"),
        params={"correlation_id": rejected.headers["X-Request-ID"]},
    ).json()

    [attempt] = found["items"]
    assert attempt["outcome"] == "rejected"
    assert attempt["submitted_by"] == str(USERS_BY_HANDLE["office-maine"].id)
    assert attempt["problems"][0]["code"] == "member_not_practice_patient"


class TestDatabaseGuarantees:
    """Rules that hold even if application code has a bug, because PostgreSQL enforces them."""

    @pytest.fixture
    def request_id(self, client, auth):
        return submit(client, auth("office-hawaii"), member_number=DANIEL)["id"]

    def test_a_request_cannot_be_decided_without_recording_who_decided_it(self, db, request_id):
        with pytest.raises(DBAPIError, match="decider_recorded_iff_decided"):
            db.execute(
                text(
                    "UPDATE prior_auth_requests SET status = 'decided', decided_at = now(), "
                    "assigned_reviewer_id = submitted_by, assigned_at = now() WHERE id = :id"
                ),
                {"id": request_id},
            )

    def test_a_denial_cannot_be_saved_without_a_reason(self, db, request_id):
        with pytest.raises(DBAPIError, match="denial_has_reason"):
            db.execute(
                text("UPDATE requested_procedures SET decision = 'denied' WHERE request_id = :id"),
                {"id": request_id},
            )

    def test_audit_events_cannot_be_changed_or_deleted(self, db, request_id):
        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(text("UPDATE audit_events SET action = 'request.nothing'"))
        db.rollback()
        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(text("DELETE FROM audit_events"))

    def test_a_decided_request_cannot_be_changed(self, client, auth, db, request_id):
        claimed = client.post("/v1/reviewer/queue/claim", headers=auth("reviewer-rivera")).json()
        client.post(
            f"/v1/reviewer/requests/{claimed['id']}/decision",
            headers=auth("reviewer-rivera"),
            json={
                "procedures": [
                    {"procedure_id": claimed["procedures"][0]["id"], "decision": "approved"}
                ]
            },
        )

        request = db.get(PriorAuthRequest, claimed["id"])
        assert request.status is RequestStatus.DECIDED
        request.decided_by = USERS_BY_HANDLE["reviewer-okafor"].id
        with pytest.raises(DBAPIError, match="cannot change"):
            db.commit()
        db.rollback()
        procedure = db.scalars(select(RequestedProcedure)).one()
        procedure.decision_reason = "rewritten later"
        with pytest.raises(DBAPIError, match="cannot change"):
            db.commit()
