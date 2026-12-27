"""Настройки бота из переменных окружения и файла .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SYSTEM_PROMPT = (
    "Ты — вежливый консультант компании в Telegram. Отвечай кратко, по делу и на русском языке. "
    "Помогай клиенту разобраться с услугой, уточняй детали и предлагай следующий шаг. "
    "Не выдумывай цены и условия, которых не знаешь: в таком случае предложи связаться с менеджером."
)

DEFAULT_FOLLOWUP_TEXT = (
    "Здравствуйте! Подскажите, остались ли у вас вопросы? "
    "Буду рад помочь и продолжить наш разговор."
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    bot_token: str = Field(alias="BOT_TOKEN")
    # Хранится строкой "111,222", чтобы pydantic-settings не пытался разобрать значение как JSON.
    admin_ids_raw: str = Field(default="", alias="ADMIN_IDS")

    llm_api_key: str = Field(default="", alias="LLM_API_KEY")
    llm_base_url: str = Field(default="https://api.openai.com/v1", alias="LLM_BASE_URL")
    llm_model: str = Field(default="gpt-4o-mini", alias="LLM_MODEL")
    llm_timeout_seconds: float = Field(default=30.0, alias="LLM_TIMEOUT_SECONDS")
    system_prompt: str = Field(default=DEFAULT_SYSTEM_PROMPT, alias="SYSTEM_PROMPT")
    history_limit: int = Field(default=20, alias="HISTORY_LIMIT")

    db_path: str = Field(default="data/bot.db", alias="DB_PATH")

    followup_delay_hours: float = Field(default=24.0, alias="FOLLOWUP_DELAY_HOURS")
    followup_check_interval_minutes: int = Field(default=30, alias="FOLLOWUP_CHECK_INTERVAL_MINUTES")
    followup_text: str = Field(default=DEFAULT_FOLLOWUP_TEXT, alias="FOLLOWUP_TEXT")

    @field_validator("system_prompt", "followup_text", mode="before")
    @classmethod
    def _empty_to_default(cls, value: object, info) -> object:  # type: ignore[no-untyped-def]
        if value is None or (isinstance(value, str) and not value.strip()):
            return DEFAULT_SYSTEM_PROMPT if info.field_name == "system_prompt" else DEFAULT_FOLLOWUP_TEXT
        return value

    @property
    def admin_ids(self) -> frozenset[int]:
        ids: set[int] = set()
        for part in self.admin_ids_raw.replace(";", ",").split(","):
            part = part.strip()
            if part:
                ids.add(int(part))
        return frozenset(ids)

    def ensure_data_dir(self) -> None:
        Path(self.db_path).expanduser().parent.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
