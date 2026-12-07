"""Who sees what."""

import json

from tests.helpers import DANIEL, MAYA, submit

NOTE = "Radiating leg pain for 8 weeks despite physical therapy."
DENIAL = "Conservative therapy not yet documented."
APPROVAL_NOTE = "Meets imaging criteria."


def decided_request(client, auth):
    """A Maine request for Maya: one procedure approved (with a note), one denied."""
    submit(
        client,
        auth("office-maine"),
        member_number=MAYA,
        clinical_note=NOTE,
        procedures=[{"code": "72148", "units": 1}, {"code": "97110", "units": 12}],
    )
    claimed = client.post("/v1/reviewer/queue/claim", headers=auth("reviewer-rivera")).json()
    mri, therapy = claimed["procedures"]
    client.post(
        f"/v1/reviewer/requests/{claimed['id']}/decision",
        headers=auth("reviewer-rivera"),
        json={
            "procedures": [
                {"procedure_id": mri["id"], "decision": "approved", "reason": APPROVAL_NOTE},
                {"procedure_id": therapy["id"], "decision": "denied", "reason": DENIAL},
            ]
        },
    )
    return claimed["id"]


class TestMembers:
    def test_see_each_procedures_decision_but_nothing_internal(self, client, auth):
        request_id = decided_request(client, auth)

        response = client.get(f"/v1/member/requests/{request_id}", headers=auth("member-maya"))

        body = response.json()
        assert [p["decision"] for p in body["procedures"]] == ["approved", "denied"]
        raw = json.dumps(body)
        for internal in (NOTE, DENIAL, APPROVAL_NOTE, "M54.16"):
            assert internal not in raw
        listed = json.dumps(client.get("/v1/member/requests", headers=auth("member-maya")).json())
        for internal in (NOTE, DENIAL, APPROVAL_NOTE):
            assert internal not in listed

    def test_see_only_their_own_requests(self, client, auth):
        request_id = decided_request(client, auth)
        submit(client, auth("office-hawaii"), member_number=DANIEL)

        assert (
            client.get(
                f"/v1/member/requests/{request_id}", headers=auth("member-daniel")
            ).status_code
            == 404
        )
        assert (
            len(client.get("/v1/member/requests", headers=auth("member-daniel")).json()["items"])
            == 1
        )


class TestOffices:
    def test_see_denial_reasons_but_not_reviewers_other_notes(self, client, auth):
        request_id = decided_request(client, auth)

        body = client.get(f"/v1/office/requests/{request_id}", headers=auth("office-maine")).json()

        assert body["clinical_note"] == NOTE
        assert [p["denial_reason"] for p in body["procedures"]] == [None, DENIAL]
        assert APPROVAL_NOTE not in json.dumps(body)

    def test_see_only_their_practices_requests(self, client, auth):
        # Maya is a patient of both practices; the Hawaii office still can't see Maine's request.
        request_id = decided_request(client, auth)

        assert (
            client.get(
                f"/v1/office/requests/{request_id}", headers=auth("office-hawaii")
            ).status_code
            == 404
        )
        assert (
            client.get("/v1/office/requests", headers=auth("office-hawaii")).json()["items"] == []
        )


def test_reviewers_see_only_requests_assigned_to_them(client, auth):
    submitted = submit(client, auth("office-hawaii"), member_number=DANIEL)
    assert (
        client.get(
            f"/v1/reviewer/requests/{submitted['id']}", headers=auth("reviewer-rivera")
        ).status_code
        == 404
    )


def test_admins_see_everything(client, auth):
    request_id = decided_request(client, auth)
    submit(client, auth("office-hawaii"), member_number=DANIEL)

    listed = client.get("/v1/admin/requests", headers=auth("admin-chen")).json()["items"]
    assert len(listed) == 2
    detail = client.get(f"/v1/admin/requests/{request_id}", headers=auth("admin-chen")).json()
    assert detail["clinical_note"] == NOTE
    assert [p["reason"] for p in detail["procedures"]] == [APPROVAL_NOTE, DENIAL]


def test_roles_cannot_use_each_others_endpoints(client, auth):
    assert client.get("/v1/admin/requests", headers=auth("reviewer-rivera")).status_code == 403
    assert client.get("/v1/reviewer/queue", headers=auth("office-maine")).status_code == 403
    assert client.get("/v1/office/requests", headers=auth("member-maya")).status_code == 403
