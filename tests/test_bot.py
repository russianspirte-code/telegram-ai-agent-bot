"""Тесты базы данных, LLM-клиента, касаний и вспомогательных функций."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from aiogram.exceptions import TelegramForbiddenError

from bot.config import Settings
from bot.db import Database
from bot.handlers.admin import IsAdmin, format_clients, send_broadcast
from bot.handlers.client import split_text
from bot.llm import LLMClient, LLMError
from bot.scheduler import send_followups

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
async def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    await database.init()
    yield database
    await database.close()


# ---------------------------------------------------------------- config


def test_settings_parse_admin_ids(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:abc")
    monkeypatch.setenv("ADMIN_IDS", "111, 222;333")
    settings = Settings(_env_file=None)
    assert settings.admin_ids == frozenset({111, 222, 333})
    assert settings.followup_delay_hours == 24.0


def test_settings_empty_prompt_uses_default(monkeypatch):
    monkeypatch.setenv("BOT_TOKEN", "123:abc")
    monkeypatch.setenv("SYSTEM_PROMPT", "")
    monkeypatch.setenv("ADMIN_IDS", "")
    settings = Settings(_env_file=None)
    assert settings.system_prompt
    assert settings.admin_ids == frozenset()


# ---------------------------------------------------------------- database


async def test_upsert_creates_new_client_and_updates_profile(db: Database):
    client = await db.upsert_client(1, "ivan", "Иван Петров", now=NOW)
    assert client.status == "new"
    assert client.followup_sent is False

    updated = await db.upsert_client(1, "ivan_new", "Иван П.", now=NOW + timedelta(hours=1))
    assert updated.username == "ivan_new"
    assert updated.full_name == "Иван П."
    assert updated.status == "new"
    assert updated.created_at == NOW


async def test_status_updates_and_validation(db: Database):
    await db.upsert_client(1, None, "Клиент", now=NOW)
    for status in ("active", "warm", "closed", "new"):
        await db.set_status(1, status)
        client = await db.get_client(1)
        assert client is not None and client.status == status

    with pytest.raises(ValueError):
        await db.set_status(1, "unknown")


async def test_touch_client_sets_active_and_resets_followup(db: Database):
    await db.upsert_client(1, None, "Клиент", now=NOW)
    await db.mark_followup_sent(1)
    warm = await db.get_client(1)
    assert warm is not None and warm.status == "warm" and warm.followup_sent

    later = NOW + timedelta(hours=30)
    await db.touch_client(1, now=later)
    client = await db.get_client(1)
    assert client is not None
    assert client.status == "active"
    assert client.followup_sent is False
    assert client.last_contact_at == later


async def test_history_is_ordered_and_limited(db: Database):
    await db.upsert_client(1, None, "Клиент", now=NOW)
    await db.upsert_client(2, None, "Другой", now=NOW)
    for i in range(5):
        await db.add_message(1, "user", f"вопрос {i}")
        await db.add_message(1, "assistant", f"ответ {i}")
    await db.add_message(2, "user", "чужое сообщение")

    history = await db.get_history(1, limit=4)
    assert [m["content"] for m in history] == ["вопрос 3", "ответ 3", "вопрос 4", "ответ 4"]
    assert [m["role"] for m in history] == ["user", "assistant", "user", "assistant"]

    await db.clear_history(1)
    assert await db.get_history(1) == []
    assert len(await db.get_history(2)) == 1


async def test_list_clients_and_counts(db: Database):
    await db.upsert_client(1, "a", "A", now=NOW)
    await db.upsert_client(2, "b", "B", now=NOW)
    await db.upsert_client(3, "c", "C", now=NOW)
    await db.touch_client(2, now=NOW)
    await db.set_status(3, "closed")

    assert {c.user_id for c in await db.list_clients()} == {1, 2, 3}
    assert [c.user_id for c in await db.list_clients("active")] == [2]
    assert [c.user_id for c in await db.list_clients("new")] == [1]
    assert await db.count_by_status() == {"new": 1, "active": 1, "warm": 0, "closed": 1}
    assert await db.broadcast_recipients() == [2]

    text = format_clients(await db.list_clients("active"), await db.count_by_status(), "active")
    assert "@b" in text and "active: 1" in text


# ---------------------------------------------------------------- follow-ups


async def _seed_followup_cases(db: Database) -> None:
    old = NOW - timedelta(hours=48)
    recent = NOW - timedelta(hours=2)

    await db.upsert_client(1, None, "Давно молчит, new", now=old)
    await db.upsert_client(2, None, "Давно молчит, active", now=old)
    await db.touch_client(2, now=old)
    await db.upsert_client(3, None, "Писал недавно", now=recent)
    await db.touch_client(3, now=recent)
    await db.upsert_client(4, None, "Уже получил касание", now=old)
    await db.touch_client(4, now=old)
    await db.mark_followup_sent(4)
    await db.upsert_client(5, None, "Закрыт", now=old)
    await db.set_status(5, "closed")


async def test_followup_candidates_query(db: Database):
    await _seed_followup_cases(db)
    candidates = await db.followup_candidates(delay_hours=24, now=NOW)
    assert [c.user_id for c in candidates] == [1, 2]

    # При большем пороге никто ещё не считается неактивным.
    assert await db.followup_candidates(delay_hours=72, now=NOW) == []


async def test_send_followups_marks_clients_warm(db: Database):
    await _seed_followup_cases(db)
    bot = SimpleNamespace(send_message=AsyncMock())

    stats = await send_followups(bot, db, 24, "Вы тут?", send_delay=0)  # type: ignore[arg-type]

    assert stats == {"candidates": 2, "sent": 2, "blocked": 0, "failed": 0}
    assert bot.send_message.await_count == 2
    for user_id in (1, 2):
        client = await db.get_client(user_id)
        assert client is not None and client.followup_sent and client.status == "warm"

    # Повторный запуск не отправляет касание второй раз.
    again = await send_followups(bot, db, 24, "Вы тут?", send_delay=0)  # type: ignore[arg-type]
    assert again["candidates"] == 0


async def test_send_followups_closes_blocked_client(db: Database):
    await db.upsert_client(1, None, "Заблокировал", now=NOW - timedelta(hours=48))
    bot = SimpleNamespace(
        send_message=AsyncMock(
            side_effect=TelegramForbiddenError(method=SimpleNamespace(), message="bot was blocked")  # type: ignore[arg-type]
        )
    )
    stats = await send_followups(bot, db, 24, "Вы тут?", send_delay=0)  # type: ignore[arg-type]
    assert stats["blocked"] == 1 and stats["sent"] == 0
    client = await db.get_client(1)
    assert client is not None and client.status == "closed"


# ---------------------------------------------------------------- LLM


def _llm(handler) -> LLMClient:
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return LLMClient("test-key", "https://llm.example/v1/", "test-model", http_client=http_client)


async def test_llm_sends_system_prompt_and_history():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "  Здравствуйте!  "}}]})

    llm = _llm(handler)
    history = [
        {"role": "user", "content": "Привет"},
        {"role": "assistant", "content": "Добрый день"},
        {"role": "user", "content": "Сколько стоит?"},
    ]
    answer = await llm.complete(history, "Ты консультант.")

    assert answer == "Здравствуйте!"
    assert captured["url"] == "https://llm.example/v1/chat/completions"
    assert captured["auth"] == "Bearer test-key"
    assert captured["body"]["model"] == "test-model"
    assert captured["body"]["messages"][0] == {"role": "system", "content": "Ты консультант."}
    assert captured["body"]["messages"][1:] == history


async def test_llm_http_error_raises():
    llm = _llm(lambda request: httpx.Response(500, json={"error": "boom"}))
    with pytest.raises(LLMError, match="500"):
        await llm.ask("Вопрос", "Промпт")


async def test_llm_timeout_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    llm = _llm(handler)
    with pytest.raises(LLMError, match="ожидания"):
        await llm.ask("Вопрос", "Промпт")


async def test_llm_malformed_response_raises():
    llm = _llm(lambda request: httpx.Response(200, json={"unexpected": True}))
    with pytest.raises(LLMError):
        await llm.ask("Вопрос", "Промпт")


# ---------------------------------------------------------------- admin & utils


async def test_admin_filter():
    settings = SimpleNamespace(admin_ids=frozenset({42}))
    admin_filter = IsAdmin()
    assert await admin_filter(SimpleNamespace(from_user=SimpleNamespace(id=42)), settings)  # type: ignore[arg-type]
    assert not await admin_filter(SimpleNamespace(from_user=SimpleNamespace(id=7)), settings)  # type: ignore[arg-type]
    assert not await admin_filter(SimpleNamespace(from_user=None), settings)  # type: ignore[arg-type]


async def test_broadcast_counts_delivery():
    async def send_message(user_id: int, text: str) -> None:
        if user_id == 2:
            raise TelegramForbiddenError(method=SimpleNamespace(), message="blocked")  # type: ignore[arg-type]

    bot = SimpleNamespace(send_message=AsyncMock(side_effect=send_message))
    stats = await send_broadcast(bot, [1, 2, 3], "Новости", delay=0)  # type: ignore[arg-type]
    assert stats == {"total": 3, "sent": 2, "blocked": 1, "failed": 0}


def test_split_text():
    assert split_text("коротко") == ["коротко"]
    long_text = ("строка текста\n" * 600).strip()
    parts = split_text(long_text)
    assert len(parts) > 1
    assert all(len(p) <= 4096 for p in parts)
    assert "".join(parts).replace("\n", "") == long_text.replace("\n", "")
