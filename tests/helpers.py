"""Building blocks shared by the API tests."""

from typing import Any

from fastapi.testclient import TestClient

# Seeded members (see prior_auth/seed.py).
MAYA = "OXH100001"  # patient of both practices; open-ended coverage; Dr. Okafor treats her
DANIEL = "OXH100002"  # Hawaii patient; covered through 2026-12-31
PRIYA = "OXH100003"  # Maine patient; coverage lapsed at the end of 2025
TOM = "OXH100004"  # covered, but nobody's patient


def submission(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "member_number": MAYA,
        "diagnosis_code": "M54.16",
        "date_of_service": "2026-04-01",
        "procedures": [{"code": "72148", "units": 1}],
        "clinical_note": "Radiating leg pain for 8 weeks despite physical therapy.",
    }
    body.update(overrides)
    return body


def submit(client: TestClient, headers: dict[str, str], **overrides: Any) -> dict[str, Any]:
    """Submit a request that is expected to be accepted; return the created request."""
    response = client.post("/v1/office/requests", json=submission(**overrides), headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def problem_codes(response_body: dict[str, Any]) -> list[str]:
    return [error["code"] for error in response_body.get("errors", [])]
