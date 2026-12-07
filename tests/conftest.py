"""Test setup.

Tests run against a real PostgreSQL database (several rules are enforced by the database
itself, so SQLite would not test them). Point TEST_DATABASE_URL at an empty database; it is
migrated down and up once per run, and every test starts from freshly seeded data.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from prior_auth.config import Settings
from prior_auth.identity import issue_token
from prior_auth.main import create_app
from prior_auth.models import Base
from prior_auth.seed import USERS_BY_HANDLE, seed

DEFAULT_TEST_DATABASE_URL = (
    "postgresql+psycopg://prior_auth:prior_auth@localhost:5432/prior_auth_test"
)

# "Now" for every test: 05:00 UTC on 10 March 2026. That is 01:00 on 10 March in Maine
# (EDT) but still 19:00 on 9 March in Hawaii, which the time zone tests rely on.
NOW = datetime(2026, 3, 10, 5, 0, tzinfo=UTC)


class FixedClock:
    def __init__(self, now: datetime) -> None:
        self.current = now

    def now(self) -> datetime:
        return self.current


class TestEnvironment(BaseSettings):
    """Reads TEST_DATABASE_URL from the environment or .env, like the app's own settings."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    test_database_url: str = DEFAULT_TEST_DATABASE_URL


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(
        database_url=TestEnvironment().test_database_url,
        identity_token_secret=SecretStr("test-secret-that-is-at-least-32-bytes-long"),
    )


@pytest.fixture(scope="session")
def migrated_database(settings: Settings) -> str:
    config = Config(str(Path(__file__).parent.parent / "alembic.ini"))
    config.attributes["database_url"] = settings.database_url
    config.attributes["configure_logger"] = False
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    return settings.database_url


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(NOW)


@pytest.fixture
def app(settings: Settings, migrated_database: str, clock: FixedClock) -> Iterator[FastAPI]:
    app = create_app(settings, clock)
    session_factory: sessionmaker[Session] = app.state.session_factory
    with session_factory() as session:
        tables = ", ".join(table.name for table in Base.metadata.sorted_tables)
        session.execute(text(f"TRUNCATE {tables} CASCADE"))
        seed(session)
        session.commit()
    yield app
    session_factory.kw["bind"].dispose()


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture
def db(app: FastAPI) -> Iterator[Session]:
    """A separate session for looking at (or tampering with) the database directly."""
    with app.state.session_factory() as session:
        yield session


@pytest.fixture
def auth(settings: Settings):
    """auth("office-maine") -> headers carrying a token for that seeded user."""

    def headers_for(handle: str) -> dict[str, str]:
        user = USERS_BY_HANDLE[handle]
        # Token expiry is checked against the real clock, not the test's fixed one.
        token = issue_token(settings, user.id, user.role, datetime.now(UTC))
        return {"Authorization": f"Bearer {token}"}

    return headers_for
