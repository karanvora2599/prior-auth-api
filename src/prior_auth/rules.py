"""Business rules for accepting a prior authorization request.

Everything here is a pure function of its inputs (no database, no clock, no HTTP), so each
rule can be read, changed and tested on its own. The service layer gathers the facts the
rules need and stores the result.

``check_submission`` reports every problem it finds rather than stopping at the first, so an
office can fix everything in one go.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from prior_auth.codes import normalize_icd10, procedure_code_system
from prior_auth.problems import Problem

# Above this many units of one procedure, the office must confirm the number is intended.
MAX_UNITS_WITHOUT_CONFIRMATION = 30


@dataclass(frozen=True)
class ProcedureLine:
    code: str
    units: int
    high_units_confirmed: bool = False


@dataclass(frozen=True)
class Submission:
    member_number: str  # as printed on the member's insurance card
    diagnosis_code: str
    date_of_service: date
    procedures: Sequence[ProcedureLine]


@dataclass(frozen=True)
class CoveragePeriod:
    starts_on: date
    ends_on: date | None  # inclusive; None means open-ended

    def covers(self, day: date) -> bool:
        return self.starts_on <= day and (self.ends_on is None or day <= self.ends_on)


@dataclass(frozen=True)
class SubmissionFacts:
    """What the rules need to know beyond the submission itself."""

    today_at_practice: date  # the calendar date where the practice is, not where we are
    practice_timezone: str
    member_is_practice_patient: bool
    member_coverage: Sequence[CoveragePeriod]


def check_submission(submission: Submission, facts: SubmissionFacts) -> list[Problem]:
    problems: list[Problem] = []
    problems += _check_member(facts)
    problems += _check_diagnosis(submission.diagnosis_code)
    problems += _check_procedures(submission.procedures)
    problems += _check_date_of_service(submission.date_of_service, facts)
    # Coverage is only checked for the practice's own patients, so an office cannot use
    # this endpoint to learn anything about members who aren't theirs.
    if facts.member_is_practice_patient:
        problems += _check_coverage(submission.date_of_service, facts.member_coverage)
    return problems


def latest_allowed_date_of_service(today: date) -> date:
    """One year from today. Feb 29 maps to Feb 28 in a non-leap year."""
    try:
        return today.replace(year=today.year + 1)
    except ValueError:
        return today.replace(year=today.year + 1, day=28)


def _check_member(facts: SubmissionFacts) -> list[Problem]:
    if facts.member_is_practice_patient:
        return []
    # Same answer whether the member doesn't exist or just isn't linked to this practice.
    return [
        Problem(
            "member_number",
            "member_not_practice_patient",
            "This member is not linked to your practice as a patient. Check the member number; "
            "if it is right, ask provider relations to link the patient to your practice.",
        )
    ]


def _check_diagnosis(diagnosis_code: str) -> list[Problem]:
    if normalize_icd10(diagnosis_code) is not None:
        return []
    return [
        Problem(
            "diagnosis_code",
            "invalid_icd10_code",
            f"'{diagnosis_code}' is not a valid ICD-10-CM code. Use a code such as M54.16: a "
            "letter, a digit, a letter or digit, then optionally a dot and up to four more.",
        )
    ]


def _check_procedures(procedures: Sequence[ProcedureLine]) -> list[Problem]:
    if not procedures:
        return [Problem("procedures", "no_procedures", "Include at least one procedure.")]

    problems: list[Problem] = []
    first_line_for_code: dict[str, int] = {}
    for index, line in enumerate(procedures):
        field = f"procedures[{index}]"

        if procedure_code_system(line.code) is None:
            problems.append(
                Problem(
                    f"{field}.code",
                    "invalid_procedure_code",
                    f"'{line.code}' is not a valid CPT or HCPCS code. CPT codes are five "
                    "characters: four digits then a digit, F, T or U (e.g. 72148). HCPCS codes "
                    "are a letter A-V then four digits (e.g. E0601).",
                )
            )

        if line.code in first_line_for_code:
            first = first_line_for_code[line.code]
            problems.append(
                Problem(
                    f"{field}.code",
                    "duplicate_procedure_code",
                    f"{line.code} is also listed at procedures[{first}]. List each code once, "
                    "with the total number of units.",
                )
            )
        else:
            first_line_for_code[line.code] = index

        if line.units < 1:
            problems.append(
                Problem(
                    f"{field}.units",
                    "units_not_positive",
                    "Units must be at least 1.",
                )
            )
        elif line.units > MAX_UNITS_WITHOUT_CONFIRMATION and not line.high_units_confirmed:
            problems.append(
                Problem(
                    f"{field}.units",
                    "units_need_confirmation",
                    f"{line.units} units of {line.code} is more than "
                    f"{MAX_UNITS_WITHOUT_CONFIRMATION}, which is usually a typo. Correct the "
                    "units, or if the number is right, resubmit with high_units_confirmed set "
                    "to true on this procedure.",
                )
            )
    return problems


def _check_date_of_service(date_of_service: date, facts: SubmissionFacts) -> list[Problem]:
    today = facts.today_at_practice
    if date_of_service < today:
        return [
            Problem(
                "date_of_service",
                "date_of_service_in_past",
                f"{date_of_service} has already passed (it is {today} in your practice's time "
                f"zone, {facts.practice_timezone}). Prior authorization is only for planned "
                "services; services already performed go through retro review instead.",
            )
        ]
    latest = latest_allowed_date_of_service(today)
    if date_of_service > latest:
        return [
            Problem(
                "date_of_service",
                "date_of_service_too_far_ahead",
                f"{date_of_service} is more than a year away. The latest date of service we "
                f"accept today is {latest}; submit closer to the date.",
            )
        ]
    return []


def _check_coverage(date_of_service: date, coverage: Sequence[CoveragePeriod]) -> list[Problem]:
    if any(period.covers(date_of_service) for period in coverage):
        return []
    return [
        Problem(
            "date_of_service",
            "no_active_coverage",
            f"The member has no active coverage on {date_of_service}. Check the date of service "
            "and the member's eligibility.",
        )
    ]
