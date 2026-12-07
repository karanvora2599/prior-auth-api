from datetime import timedelta

from sqlalchemy import select

from prior_auth.models import PriorAuthRequest, TreatingRelationship
from prior_auth.seed import USERS_BY_HANDLE, seed_id
from tests.helpers import DANIEL, MAYA, problem_codes, submit

RIVERA = USERS_BY_HANDLE["reviewer-rivera"].id
OKAFOR = USERS_BY_HANDLE["reviewer-okafor"].id  # treats Maya


def claim(client, auth, handle="reviewer-rivera"):
    return client.post("/v1/reviewer/queue/claim", headers=auth(handle))


def approve_all(request_body):
    return {
        "procedures": [
            {"procedure_id": p["id"], "decision": "approved"} for p in request_body["procedures"]
        ]
    }


class TestQueue:
    def test_reviewers_claim_the_oldest_request_first(self, client, auth, clock):
        first = submit(client, auth("office-hawaii"), member_number=DANIEL)
        clock.current += timedelta(minutes=5)
        second = submit(client, auth("office-hawaii"), member_number=DANIEL)

        assert claim(client, auth).json()["id"] == first["id"]
        assert claim(client, auth).json()["id"] == second["id"]
        assert claim(client, auth).status_code == 204

    def test_a_claimed_request_belongs_to_the_reviewer(self, client, auth):
        submitted = submit(client, auth("office-hawaii"), member_number=DANIEL)
        claimed = claim(client, auth).json()

        assert claimed["status"] == "in_review"
        assert (
            client.get("/v1/reviewer/queue", headers=auth("reviewer-okafor")).json()["items"] == []
        )
        assert (
            client.get(
                f"/v1/reviewer/requests/{submitted['id']}", headers=auth("reviewer-okafor")
            ).status_code
            == 404
        )

    def test_a_reviewer_never_gets_a_request_for_their_own_patient(self, client, auth):
        submit(client, auth("office-maine"), member_number=MAYA)

        assert (
            client.get("/v1/reviewer/queue", headers=auth("reviewer-okafor")).json()["items"] == []
        )
        assert claim(client, auth, "reviewer-okafor").status_code == 204
        assert claim(client, auth, "reviewer-rivera").status_code == 200

    def test_a_request_being_claimed_elsewhere_is_skipped_not_waited_for(
        self, client, auth, db, clock
    ):
        first = submit(client, auth("office-hawaii"), member_number=DANIEL)
        clock.current += timedelta(minutes=5)
        second = submit(client, auth("office-hawaii"), member_number=DANIEL)

        # Another reviewer's transaction is in the middle of claiming the oldest request.
        db.execute(
            select(PriorAuthRequest).where(PriorAuthRequest.id == first["id"]).with_for_update()
        )
        assert claim(client, auth).json()["id"] == second["id"]
        db.rollback()


class TestDecisions:
    def test_a_reviewer_decides_each_procedure(self, client, auth):
        submit(
            client,
            auth("office-maine"),
            procedures=[{"code": "72148", "units": 1}, {"code": "97110", "units": 12}],
        )
        claimed = claim(client, auth).json()
        mri, therapy = claimed["procedures"]

        response = client.post(
            f"/v1/reviewer/requests/{claimed['id']}/decision",
            headers=auth("reviewer-rivera"),
            json={
                "procedures": [
                    {"procedure_id": mri["id"], "decision": "approved"},
                    {
                        "procedure_id": therapy["id"],
                        "decision": "denied",
                        "reason": "Exceeds the 8 visits supported by the clinical documentation.",
                    },
                ]
            },
        )

        assert response.status_code == 200, response.text
        decided = response.json()
        assert (decided["status"], decided["outcome"]) == ("decided", "partially_approved")
        assert [p["decision"] for p in decided["procedures"]] == ["approved", "denied"]

    def test_every_procedure_must_be_decided_at_once(self, client, auth):
        submit(
            client,
            auth("office-maine"),
            procedures=[{"code": "72148", "units": 1}, {"code": "97110", "units": 12}],
        )
        claimed = claim(client, auth).json()

        response = client.post(
            f"/v1/reviewer/requests/{claimed['id']}/decision",
            headers=auth("reviewer-rivera"),
            json={
                "procedures": [
                    {"procedure_id": claimed["procedures"][0]["id"], "decision": "approved"}
                ]
            },
        )

        assert response.status_code == 422
        assert problem_codes(response.json()) == ["procedure_not_decided"]
        assert (
            client.get(
                f"/v1/reviewer/requests/{claimed['id']}", headers=auth("reviewer-rivera")
            ).json()["status"]
            == "in_review"
        )

    def test_a_denial_needs_a_reason(self, client, auth):
        submit(client, auth("office-maine"))
        claimed = claim(client, auth).json()

        response = client.post(
            f"/v1/reviewer/requests/{claimed['id']}/decision",
            headers=auth("reviewer-rivera"),
            json={
                "procedures": [
                    {
                        "procedure_id": claimed["procedures"][0]["id"],
                        "decision": "denied",
                        "reason": "   ",
                    }
                ]
            },
        )

        assert problem_codes(response.json()) == ["denial_reason_required"]

    def test_decisions_are_final(self, client, auth):
        submit(client, auth("office-maine"))
        claimed = claim(client, auth).json()
        url = f"/v1/reviewer/requests/{claimed['id']}/decision"
        client.post(url, headers=auth("reviewer-rivera"), json=approve_all(claimed))

        response = client.post(url, headers=auth("reviewer-rivera"), json=approve_all(claimed))
        assert response.status_code == 409
        assert response.json()["code"] == "already_decided"

    def test_only_the_assigned_reviewer_can_decide(self, client, auth):
        submit(client, auth("office-hawaii"), member_number=DANIEL)
        claimed = claim(client, auth, "reviewer-okafor").json()

        response = client.post(
            f"/v1/reviewer/requests/{claimed['id']}/decision",
            headers=auth("reviewer-rivera"),
            json=approve_all(claimed),
        )
        assert response.status_code == 404

    def test_a_reviewer_who_starts_treating_the_patient_cannot_decide(self, client, auth, db):
        submit(client, auth("office-hawaii"), member_number=DANIEL)
        claimed = claim(client, auth).json()
        db.add(TreatingRelationship(reviewer_id=RIVERA, member_id=seed_id("member:daniel")))
        db.commit()

        response = client.post(
            f"/v1/reviewer/requests/{claimed['id']}/decision",
            headers=auth("reviewer-rivera"),
            json=approve_all(claimed),
        )
        assert response.status_code == 403
        assert response.json()["code"] == "conflict_of_interest"


class TestReassignment:
    def reassign(self, client, auth, request_id, reviewer_id):
        return client.post(
            f"/v1/admin/requests/{request_id}/reassign",
            headers=auth("admin-chen"),
            json={"reviewer_id": str(reviewer_id), "note": "Rivera is out"},
        )

    def test_an_admin_hands_a_claimed_request_to_another_reviewer(self, client, auth):
        submit(client, auth("office-hawaii"), member_number=DANIEL)
        claimed = claim(client, auth).json()

        response = self.reassign(client, auth, claimed["id"], OKAFOR)

        assert response.status_code == 200
        assert response.json()["assigned_reviewer_id"] == str(OKAFOR)
        assert (
            client.get(
                f"/v1/reviewer/requests/{claimed['id']}", headers=auth("reviewer-rivera")
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/v1/reviewer/requests/{claimed['id']}/decision",
                headers=auth("reviewer-okafor"),
                json=approve_all(claimed),
            ).status_code
            == 200
        )

    def test_an_admin_can_assign_straight_from_the_queue(self, client, auth):
        submitted = submit(client, auth("office-hawaii"), member_number=DANIEL)
        response = self.reassign(client, auth, submitted["id"], RIVERA)
        assert response.json()["status"] == "in_review"

    def test_never_to_a_reviewer_who_treats_the_patient(self, client, auth):
        submitted = submit(client, auth("office-maine"), member_number=MAYA)
        response = self.reassign(client, auth, submitted["id"], OKAFOR)
        assert problem_codes(response.json()) == ["conflict_of_interest"]

    def test_only_to_reviewers(self, client, auth):
        submitted = submit(client, auth("office-maine"))
        response = self.reassign(client, auth, submitted["id"], USERS_BY_HANDLE["admin-chen"].id)
        assert problem_codes(response.json()) == ["not_a_reviewer"]

    def test_not_once_decided(self, client, auth):
        submit(client, auth("office-maine"))
        claimed = claim(client, auth).json()
        client.post(
            f"/v1/reviewer/requests/{claimed['id']}/decision",
            headers=auth("reviewer-rivera"),
            json=approve_all(claimed),
        )
        assert self.reassign(client, auth, claimed["id"], OKAFOR).status_code == 409


def test_team_leads_see_open_requests_per_reviewer(client, auth):
    for _ in range(2):
        submit(client, auth("office-hawaii"), member_number=DANIEL)
        claim(client, auth)

    workload = client.get("/v1/admin/reviewer-workload", headers=auth("admin-chen")).json()
    assert [(w["display_name"], w["open_requests"]) for w in workload] == [
        ("Alex Rivera, RN", 2),
        ("Dr. Sam Okafor, MD", 0),
    ]
