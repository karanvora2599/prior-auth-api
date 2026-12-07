"""Synthetic seed data: practices, members, coverage, users. No real people.

Run with ``uv run seed-data``. Safe to run more than once: rows are upserted by fixed IDs, so
tokens from ``dev-token`` keep working across reseeds.
"""

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session

from prior_auth.config import get_settings
from prior_auth.db import make_session_factory
from prior_auth.models import (
    Coverage,
    Member,
    Practice,
    PracticePatient,
    Role,
    TreatingRelationship,
    User,
)

_NAMESPACE = uuid.UUID("6f1c1c0e-5b0e-4c55-9a51-2b1f3a7e9d10")


def seed_id(name: str) -> uuid.UUID:
    """A stable ID derived from a readable name, so IDs are the same on every machine."""
    return uuid.uuid5(_NAMESPACE, name)


@dataclass(frozen=True)
class SeedUser:
    handle: str
    role: Role
    display_name: str
    practice: str | None = None
    member: str | None = None

    @property
    def id(self) -> uuid.UUID:
        return seed_id(f"user:{self.handle}")


PRACTICES = {
    "maine": ("Maple Hollow Family Medicine (Bangor, ME)", "America/New_York"),
    "hawaii": ("Ohana Bay Orthopedics (Honolulu, HI)", "Pacific/Honolulu"),
}

# member key -> (member number, first name, last name, date of birth)
MEMBERS = {
    "maya": ("OXH100001", "Maya", "Thompson", date(1984, 5, 12)),
    "daniel": ("OXH100002", "Daniel", "Kealoha", date(1971, 11, 3)),
    "priya": ("OXH100003", "Priya", "Shah", date(1990, 2, 27)),
    "tom": ("OXH100004", "Tom", "Becker", date(1958, 8, 19)),
}

# member key -> list of (plan, starts_on, ends_on)
COVERAGE = {
    "maya": [("Oxbridge Gold PPO", date(2025, 1, 1), None)],
    "daniel": [("Oxbridge Silver HMO", date(2026, 1, 1), date(2026, 12, 31))],
    "priya": [("Oxbridge Bronze HMO", date(2024, 1, 1), date(2025, 12, 31))],  # lapsed
    "tom": [("Oxbridge Gold PPO", date(2020, 1, 1), None)],
}

# Which members are patients of which practice. Tom is nobody's patient.
PRACTICE_PATIENTS = [
    ("maine", "maya"),
    ("maine", "priya"),
    ("hawaii", "daniel"),
    ("hawaii", "maya"),
]

USERS = [
    SeedUser("office-maine", Role.OFFICE, "Maple Hollow front desk", practice="maine"),
    SeedUser("office-hawaii", Role.OFFICE, "Ohana Bay front desk", practice="hawaii"),
    SeedUser("member-maya", Role.MEMBER, "Maya Thompson", member="maya"),
    SeedUser("member-daniel", Role.MEMBER, "Daniel Kealoha", member="daniel"),
    SeedUser("reviewer-rivera", Role.REVIEWER, "Alex Rivera, RN"),
    SeedUser("reviewer-okafor", Role.REVIEWER, "Dr. Sam Okafor, MD"),
    SeedUser("admin-chen", Role.ADMIN, "Jordan Chen (Operations)"),
]
USERS_BY_HANDLE = {user.handle: user for user in USERS}

# Dr. Okafor also practices and treats Maya, so must never review her requests.
TREATING = [("reviewer-okafor", "maya")]


def seed(session: Session) -> None:
    for key, (name, timezone) in PRACTICES.items():
        session.merge(Practice(id=seed_id(f"practice:{key}"), name=name, timezone=timezone))

    for key, (number, first, last, born) in MEMBERS.items():
        session.merge(
            Member(
                id=seed_id(f"member:{key}"),
                member_number=number,
                first_name=first,
                last_name=last,
                date_of_birth=born,
            )
        )
        for plan, starts_on, ends_on in COVERAGE[key]:
            session.merge(
                Coverage(
                    id=seed_id(f"coverage:{key}:{plan}"),
                    member_id=seed_id(f"member:{key}"),
                    plan_name=plan,
                    starts_on=starts_on,
                    ends_on=ends_on,
                )
            )
    session.flush()

    for practice, member in PRACTICE_PATIENTS:
        session.merge(
            PracticePatient(
                practice_id=seed_id(f"practice:{practice}"), member_id=seed_id(f"member:{member}")
            )
        )

    for user in USERS:
        session.merge(
            User(
                id=user.id,
                role=user.role,
                display_name=user.display_name,
                practice_id=seed_id(f"practice:{user.practice}") if user.practice else None,
                member_id=seed_id(f"member:{user.member}") if user.member else None,
            )
        )
    session.flush()

    for reviewer, member in TREATING:
        session.merge(
            TreatingRelationship(
                reviewer_id=USERS_BY_HANDLE[reviewer].id, member_id=seed_id(f"member:{member}")
            )
        )


def main() -> None:
    session_factory = make_session_factory(get_settings().database_url)
    with session_factory() as session:
        seed(session)
        session.commit()
    print(f"Seeded {len(PRACTICES)} practices, {len(MEMBERS)} members, {len(USERS)} users.")
    print("Mint a token with: uv run dev-token <handle>   (uv run dev-token --list)")


if __name__ == "__main__":
    main()
