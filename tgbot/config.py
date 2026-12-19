import os
from dataclasses import dataclass


def _required(*names: str) -> str:
    for n in names:
        v = os.getenv(n, "").strip()
        if v:
            return v
    raise RuntimeError(f"Missing environment variable {' or '.join(names)}")


@dataclass(frozen=True)
class Config:
    bot_token: str
    admin_user_id: int
    database_url: str
    webhook_secret: str
    log_level: str

    @staticmethod
    def load() -> "Config":
        return Config(
            bot_token=_required("BOT_TOKEN"),
            admin_user_id=int(_required("ADMIN_USER_ID")),
            database_url=_required("DATABASE_URL", "POSTGRES_URL"),
            webhook_secret=_required("WEBHOOK_SECRET"),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        )
