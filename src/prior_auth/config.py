from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, read from environment variables (or a local .env file)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://prior_auth:prior_auth@localhost:5432/prior_auth"

    # Shared secret for verifying tokens from the identity service. Faked locally with
    # HS256; in production this would be the identity provider's public key (RS256/JWKS).
    identity_token_secret: SecretStr = SecretStr("local-development-only-secret-change-me")
    identity_token_algorithm: str = "HS256"

    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
