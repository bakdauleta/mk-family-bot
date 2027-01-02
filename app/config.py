"""Настройки приложения. Все секреты приходят только из переменных окружения."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = f"sqlite:///{ROOT / 'mk_family.db'}"
    menu_xlsx: str = str(ROOT / "data" / "MK_Family_menu_database.xlsx")

    # AI-парсер. Без ключа бот работает на запасном парсере правил.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite,gemini-3.5-flash-lite"  # первая отвечает быстрее, вторая работает, если первая зависла или кончился лимит
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-haiku-5-5"
    llm_timeout_sec: float = 8.0

    # WhatsApp через песочницу 360dialog
    d360_api_key: str = ""
    d360_base_url: str = "https://waba-sandbox.360dialog.io"
    railway_public_domain: str = ""  # Railway задаёт сам

    # WhatsApp через Meta Cloud API
    meta_access_token: str = ""
    meta_phone_number_id: str = ""
    meta_waba_id: str = ""  # ID аккаунта для обмена сообщениями: по нему бот сам подписывается на сообщения
    meta_app_secret: str = ""
    meta_verify_token: str = ""
    meta_graph_version: str = "v23.0"

    # WhatsApp через Twilio (запасной канал)
    twilio_auth_token: str = ""
    twilio_account_sid: str = ""
    twilio_whatsapp_from: str = ""
    twilio_sandbox_code: str = ""
    public_base_url: str = ""
    twilio_validate_signature: bool = True

    # Страница оператора
    operator_token: str = ""

    # Актобе живёт по UTC+5 без перехода на летнее время
    utc_offset_hours: int = 5

    # Защита от спама: сообщений в минуту на один диалог
    rate_limit_per_minute: int = 30

    @property
    def sqlalchemy_url(self) -> str:
        url = self.database_url or f"sqlite:///{ROOT / 'mk_family.db'}"
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"):]
        if url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://"):]
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
