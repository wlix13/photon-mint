from dataclasses import dataclass
from enum import StrEnum

DEFAULT_AI_RECEIPT_MODEL = "@cf/mistralai/mistral-small-3.1-24b-instruct"


def _opt_env_str(env: object, name: str) -> str | None:
    raw = getattr(env, name, None)
    if not raw:
        return None
    val = str(raw).strip()
    return val or None


class Environment(StrEnum):
    PRODUCTION = "production"
    LOCAL = "local"


@dataclass(frozen=True)
class Config:
    environment: Environment
    dev_user_email: str | None
    allrates_api_key: str | None = None
    email_domain: str | None = None
    ai_receipt_model: str = DEFAULT_AI_RECEIPT_MODEL
    ai_gateway_id: str | None = None
    vapid_public_key: str | None = None
    vapid_private_key: str | None = None
    vapid_subject: str | None = None

    @classmethod
    def from_env(cls, env: object) -> "Config":
        environment = parse_environment(str(getattr(env, "ENVIRONMENT", "") or ""))
        return cls(
            environment=environment,
            dev_user_email=_opt_env_str(env, "DEV_USER_EMAIL"),
            allrates_api_key=_opt_env_str(env, "ALLRATES_API_KEY"),
            email_domain=_opt_env_str(env, "EMAIL_DOMAIN"),
            ai_receipt_model=_opt_env_str(env, "AI_RECEIPT_MODEL") or DEFAULT_AI_RECEIPT_MODEL,
            ai_gateway_id=_opt_env_str(env, "AI_GATEWAY_ID"),
            vapid_public_key=_opt_env_str(env, "VAPID_PUBLIC_KEY"),
            vapid_private_key=_opt_env_str(env, "VAPID_PRIVATE_KEY"),
            vapid_subject=_opt_env_str(env, "VAPID_SUBJECT"),
        )


def parse_environment(raw: str) -> Environment:
    try:
        return Environment(raw)
    except ValueError:
        return Environment.PRODUCTION
