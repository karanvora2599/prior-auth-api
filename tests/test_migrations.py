from pathlib import Path

from alembic import command
from alembic.config import Config


def test_models_match_the_migrations(migrated_database):
    """Fails if a model was changed without a migration (or the other way round)."""
    config = Config(str(Path(__file__).parent.parent / "alembic.ini"))
    config.attributes["database_url"] = migrated_database
    config.attributes["configure_logger"] = False
    command.check(config)
