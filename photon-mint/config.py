from dataclasses import dataclass
from enum import StrEnum


class Environment(StrEnum):
    PRODUCTION = "production"
    LOCAL = "local"


@dataclass(frozen=True)
class Config:
    environment: Environment
    dev_user_email: str | None
    allrates_api_key: str | None = None

    @classmethod
    def from_env(cls, env: object) -> "Config":
        environment = parse_environment(str(getattr(env, "ENVIRONMENT", "") or ""))
        raw_email = getattr(env, "DEV_USER_EMAIL", None)
        dev_email = str(raw_email) if raw_email else None
        raw_key = getattr(env, "ALLRATES_API_KEY", None)
        api_key = str(raw_key) if raw_key else None
        return cls(
            environment=environment,
            dev_user_email=dev_email,
            allrates_api_key=api_key,
        )


def parse_environment(raw: str) -> Environment:
    try:
        return Environment(raw)
    except ValueError:
        return Environment.PRODUCTION
