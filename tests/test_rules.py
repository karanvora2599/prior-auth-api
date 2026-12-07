"""Unit tests for the submission rules. Pure functions, so no database or HTTP."""

from datetime import date

import pytest

from prior_auth.codes import normalize_icd10, procedure_code_system
from prior_auth.models import CodeSystem
from prior_auth.rules import (
    CoveragePeriod,
    ProcedureLine,
    Submission,
    SubmissionFacts,
    check_submission,
    latest_allowed_date_of_service,
)

TODAY = date(2026, 3, 10)


def make_submission(**overrides) -> Submission:
    fields = {
        "member_number": "OXH100001",
        "diagnosis_code": "M54.16",
        "date_of_service": date(2026, 4, 1),
        "procedures": [ProcedureLine("72148", 1)],
    }
    fields.update(overrides)
    return Submission(**fields)


def make_facts(**overrides) -> SubmissionFacts:
    fields = {
        "today_at_practice": TODAY,
        "practice_timezone": "America/New_York",
        "member_is_practice_patient": True,
        "member_coverage": [CoveragePeriod(date(2025, 1, 1), None)],
    }
    fields.update(overrides)
    return SubmissionFacts(**fields)


def codes(problems) -> list[str]:
    return [problem.code for problem in problems]


def test_a_valid_submission_has_no_problems():
    assert check_submission(make_submission(), make_facts()) == []


def test_every_problem_is_reported_at_once():
    submission = make_submission(
        diagnosis_code="NOT-A-CODE",
        date_of_service=date(2026, 3, 9),
        procedures=[ProcedureLine("ABCDE", 0), ProcedureLine("72148", 31)],
    )
    problems = check_submission(submission, make_facts(member_is_practice_patient=False))
    assert codes(problems) == [
        "member_not_practice_patient",
        "invalid_icd10_code",
        "invalid_procedure_code",
        "units_not_positive",
        "units_need_confirmation",
        "date_of_service_in_past",
    ]


class TestDateOfService:
    def test_today_is_accepted(self):
        assert check_submission(make_submission(date_of_service=TODAY), make_facts()) == []

    def test_yesterday_is_rejected_and_points_to_retro_review(self):
        problems = check_submission(make_submission(date_of_service=date(2026, 3, 9)), make_facts())
        assert codes(problems) == ["date_of_service_in_past"]
        assert problems[0].field == "date_of_service"
        assert "retro review" in problems[0].message

    def test_exactly_one_year_out_is_accepted(self):
        submission = make_submission(date_of_service=date(2027, 3, 10))
        assert check_submission(submission, make_facts()) == []

    def test_more_than_a_year_out_is_rejected(self):
        problems = check_submission(
            make_submission(date_of_service=date(2027, 3, 11)), make_facts()
        )
        assert codes(problems) == ["date_of_service_too_far_ahead"]
        assert "2027-03-10" in problems[0].message

    def test_one_year_from_a_leap_day_is_feb_28(self):
        assert latest_allowed_date_of_service(date(2028, 2, 29)) == date(2029, 2, 28)


class TestCoverage:
    def test_no_coverage_on_the_date_of_service_is_rejected(self):
        facts = make_facts(member_coverage=[CoveragePeriod(date(2024, 1, 1), date(2026, 3, 31))])
        assert codes(check_submission(make_submission(), facts)) == ["no_active_coverage"]

    def test_coverage_end_date_is_inclusive(self):
        facts = make_facts(member_coverage=[CoveragePeriod(date(2024, 1, 1), date(2026, 4, 1))])
        assert check_submission(make_submission(), facts) == []

    def test_any_one_covering_period_is_enough(self):
        facts = make_facts(
            member_coverage=[
                CoveragePeriod(date(2024, 1, 1), date(2025, 12, 31)),
                CoveragePeriod(date(2026, 4, 1), None),
            ]
        )
        assert check_submission(make_submission(), facts) == []

    def test_is_not_checked_for_members_who_are_not_the_practices_patients(self):
        # Otherwise the response would reveal another practice's patient's coverage.
        facts = make_facts(member_is_practice_patient=False, member_coverage=[])
        assert codes(check_submission(make_submission(), facts)) == ["member_not_practice_patient"]


class TestProcedures:
    def test_at_least_one_is_required(self):
        problems = check_submission(make_submission(procedures=[]), make_facts())
        assert codes(problems) == ["no_procedures"]

    def test_thirty_units_is_fine(self):
        submission = make_submission(procedures=[ProcedureLine("72148", 30)])
        assert check_submission(submission, make_facts()) == []

    def test_more_than_thirty_units_needs_confirmation(self):
        submission = make_submission(procedures=[ProcedureLine("J1885", 31)])
        problems = check_submission(submission, make_facts())
        assert codes(problems) == ["units_need_confirmation"]
        assert problems[0].field == "procedures[0].units"
        assert "high_units_confirmed" in problems[0].message

    def test_confirmed_high_units_are_accepted(self):
        submission = make_submission(procedures=[ProcedureLine("J1885", 60, True)])
        assert check_submission(submission, make_facts()) == []

    def test_a_code_listed_twice_is_rejected(self):
        submission = make_submission(
            procedures=[
                ProcedureLine("97110", 4),
                ProcedureLine("72148", 1),
                ProcedureLine("97110", 2),
            ]
        )
        problems = check_submission(submission, make_facts())
        assert codes(problems) == ["duplicate_procedure_code"]
        assert problems[0].field == "procedures[2].code"
        assert "procedures[0]" in problems[0].message


@pytest.mark.parametrize(
    ("code", "system"),
    [
        ("72148", CodeSystem.CPT),  # Category I
        ("0001F", CodeSystem.CPT),  # Category II
        ("0042T", CodeSystem.CPT),  # Category III
        ("0001U", CodeSystem.CPT),  # Proprietary Laboratory Analyses
        ("E0601", CodeSystem.HCPCS),
        ("J1885", CodeSystem.HCPCS),
        ("7214", None),
        ("721488", None),
        ("W1234", None),  # HCPCS letters stop at V
        ("", None),
    ],
)
def test_procedure_code_formats(code, system):
    assert procedure_code_system(code) is system


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("M54.16", "M54.16"),
        ("M5416", "M54.16"),
        ("J45", "J45"),
        ("S72.001A", "S72.001A"),
        ("U07.1", "U07.1"),
        ("M54.", None),
        ("54.16", None),
        ("M54.16789", None),
    ],
)
def test_icd10_formats(raw, normalized):
    assert normalize_icd10(raw) == normalized
