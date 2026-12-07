from sqlalchemy import select

from prior_auth.models import AuditEvent, SubmissionAttempt, SubmissionOutcome
from tests.helpers import DANIEL, MAYA, PRIYA, TOM, problem_codes, submission, submit


def test_an_office_submits_a_request(client, auth, db):
    response = client.post(
        "/v1/office/requests", headers=auth("office-maine"), json=submission(diagnosis_code="m5416")
    )

    assert response.status_code == 201
    body = response.json()
    assert response.headers["Location"] == f"/v1/office/requests/{body['id']}"
    assert body["status"] == "pending"
    assert body["diagnosis_code"] == "M54.16"  # normalized
    assert body["procedures"] == [
        {
            "id": body["procedures"][0]["id"],
            "line_number": 1,
            "code": "72148",
            "code_system": "CPT",
            "units": 1,
            "high_units_confirmed": False,
            "decision": None,
            "denial_reason": None,
        }
    ]
    event = db.scalars(select(AuditEvent)).one()
    assert (str(event.request_id), event.action) == (body["id"], "request.submitted")


def test_a_rejection_lists_every_problem_with_its_field(client, auth):
    response = client.post(
        "/v1/office/requests",
        headers=auth("office-maine"),
        json=submission(
            diagnosis_code="XYZ",
            date_of_service="2026-03-01",
            procedures=[{"code": "72148", "units": 45}, {"code": "9999", "units": 1}],
        ),
    )

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    body = response.json()
    assert body["code"] == "submission_rejected"
    assert body["correlation_id"] == response.headers["X-Request-ID"]
    assert [(e["field"], e["code"]) for e in body["errors"]] == [
        ("diagnosis_code", "invalid_icd10_code"),
        ("procedures[0].units", "units_need_confirmation"),
        ("procedures[1].code", "invalid_procedure_code"),
        ("date_of_service", "date_of_service_in_past"),
    ]


class TestTimeZones:
    # At the test's "now" it is already 10 March in Maine but still 9 March in Hawaii.

    def test_a_hawaii_office_can_still_submit_for_its_today(self, client, auth):
        submit(client, auth("office-hawaii"), member_number=DANIEL, date_of_service="2026-03-09")

    def test_a_maine_office_cannot_submit_for_yesterday(self, client, auth):
        response = client.post(
            "/v1/office/requests",
            headers=auth("office-maine"),
            json=submission(date_of_service="2026-03-09"),
        )
        assert problem_codes(response.json()) == ["date_of_service_in_past"]
        assert "America/New_York" in response.json()["errors"][0]["message"]

    def test_one_year_out_is_counted_from_the_practices_today(self, client, auth):
        submit(client, auth("office-hawaii"), member_number=MAYA, date_of_service="2027-03-09")
        response = client.post(
            "/v1/office/requests",
            headers=auth("office-hawaii"),
            json=submission(date_of_service="2027-03-10"),
        )
        assert problem_codes(response.json()) == ["date_of_service_too_far_ahead"]


class TestPatientsAndCoverage:
    def test_a_member_who_is_not_the_practices_patient_is_rejected(self, client, auth):
        response = client.post(
            "/v1/office/requests",
            headers=auth("office-maine"),
            json=submission(member_number=DANIEL),
        )
        assert problem_codes(response.json()) == ["member_not_practice_patient"]

    def test_an_unknown_member_gets_the_same_answer(self, client, auth):
        unlinked = client.post(
            "/v1/office/requests", headers=auth("office-maine"), json=submission(member_number=TOM)
        ).json()
        unknown = client.post(
            "/v1/office/requests",
            headers=auth("office-maine"),
            json=submission(member_number="NOPE0000"),
        ).json()
        assert unlinked["errors"] == unknown["errors"]

    def test_lapsed_coverage_is_rejected(self, client, auth):
        response = client.post(
            "/v1/office/requests",
            headers=auth("office-maine"),
            json=submission(member_number=PRIYA),
        )
        assert problem_codes(response.json()) == ["no_active_coverage"]

    def test_coverage_is_checked_on_the_date_of_service(self, client, auth):
        # Daniel is covered through 2026-12-31.
        submit(client, auth("office-hawaii"), member_number=DANIEL, date_of_service="2026-12-31")
        response = client.post(
            "/v1/office/requests",
            headers=auth("office-hawaii"),
            json=submission(member_number=DANIEL, date_of_service="2027-01-04"),
        )
        assert problem_codes(response.json()) == ["no_active_coverage"]


def test_high_units_are_accepted_once_confirmed(client, auth):
    body = submit(
        client,
        auth("office-maine"),
        procedures=[{"code": "J1885", "units": 40, "high_units_confirmed": True}],
    )
    assert body["procedures"][0]["high_units_confirmed"] is True


class TestMalformedInput:
    def test_schema_errors_use_the_same_problem_format(self, client, auth):
        response = client.post(
            "/v1/office/requests",
            headers=auth("office-maine"),
            json=submission(
                date_of_service="next tuesday", procedures=[{"code": "72148", "units": "two"}]
            ),
        )
        assert response.status_code == 422
        body = response.json()
        assert body["code"] == "invalid_request"
        assert {e["field"] for e in body["errors"]} == {"date_of_service", "procedures[0].units"}

    def test_unknown_fields_are_rejected_rather_than_ignored(self, client, auth):
        response = client.post(
            "/v1/office/requests",
            headers=auth("office-maine"),
            json=submission(date_of_servce="2026-04-01"),
        )
        assert response.status_code == 422
        assert ("date_of_servce", "extra_forbidden") in [
            (e["field"], e["code"]) for e in response.json()["errors"]
        ]


class TestSubmissionAttemptsAreRecorded:
    def test_accepted_and_rejected_attempts_are_both_recorded(self, client, auth, db):
        accepted = submit(client, auth("office-maine"))
        client.post(
            "/v1/office/requests", headers=auth("office-maine"), json=submission(member_number=TOM)
        )

        attempts = db.scalars(select(SubmissionAttempt)).all()
        assert sorted(a.outcome for a in attempts) == [
            SubmissionOutcome.ACCEPTED,
            SubmissionOutcome.REJECTED,
        ]
        rejected = next(a for a in attempts if a.outcome is SubmissionOutcome.REJECTED)
        assert rejected.problems[0]["code"] == "member_not_practice_patient"
        assert next(a for a in attempts if a.request_id is not None).request_id.hex == accepted[
            "id"
        ].replace("-", "")

    def test_malformed_submissions_are_recorded_too(self, client, auth, db):
        response = client.post(
            "/v1/office/requests",
            headers=auth("office-maine"),
            json={"member_number": MAYA},
        )
        attempt = db.scalars(select(SubmissionAttempt)).one()
        assert attempt.outcome is SubmissionOutcome.REJECTED
        assert attempt.correlation_id == response.headers["X-Request-ID"]
        assert {p["field"] for p in attempt.problems} == {
            "diagnosis_code",
            "date_of_service",
            "procedures",
        }

    def test_a_callers_own_request_id_is_used_as_the_correlation_id(self, client, auth, db):
        headers = {**auth("office-maine"), "X-Request-ID": "partner-trace-0001"}
        response = client.post(
            "/v1/office/requests", headers=headers, json=submission(member_number=TOM)
        )
        assert response.json()["correlation_id"] == "partner-trace-0001"
        assert db.scalars(select(SubmissionAttempt)).one().correlation_id == "partner-trace-0001"


class TestIdempotency:
    def test_a_retry_with_the_same_key_returns_the_original_request(self, client, auth, db):
        headers = {**auth("office-maine"), "Idempotency-Key": "ehr-7d1f"}
        first = client.post("/v1/office/requests", headers=headers, json=submission())
        retry = client.post("/v1/office/requests", headers=headers, json=submission())

        assert (first.status_code, retry.status_code) == (201, 200)
        assert retry.headers["Idempotent-Replayed"] == "true"
        assert retry.json()["id"] == first.json()["id"]
        assert len(client.get("/v1/office/requests", headers=headers).json()["items"]) == 1

    def test_reusing_a_key_for_a_different_submission_is_rejected(self, client, auth):
        headers = {**auth("office-maine"), "Idempotency-Key": "ehr-7d1f"}
        client.post("/v1/office/requests", headers=headers, json=submission())
        response = client.post(
            "/v1/office/requests", headers=headers, json=submission(date_of_service="2026-04-02")
        )
        assert problem_codes(response.json()) == ["idempotency_key_reused"]

    def test_keys_are_scoped_to_the_practice(self, client, auth):
        key = {"Idempotency-Key": "same-key"}
        maine = submit(client, {**auth("office-maine"), **key})
        hawaii = submit(client, {**auth("office-hawaii"), **key})
        assert maine["id"] != hawaii["id"]


class TestWhoMaySubmit:
    def test_no_token_is_401(self, client):
        response = client.post("/v1/office/requests", json=submission())
        assert response.status_code == 401
        assert response.json()["code"] == "unauthenticated"

    def test_a_tampered_token_is_401(self, client, auth):
        token = auth("office-maine")["Authorization"]
        response = client.post(
            "/v1/office/requests", json=submission(), headers={"Authorization": token[:-2] + "xx"}
        )
        assert response.status_code == 401

    def test_other_roles_are_403(self, client, auth):
        for handle in ("member-maya", "reviewer-rivera", "admin-chen"):
            response = client.post("/v1/office/requests", headers=auth(handle), json=submission())
            assert response.status_code == 403, handle
