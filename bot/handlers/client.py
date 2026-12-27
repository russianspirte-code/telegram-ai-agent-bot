"""Диалог клиента с AI-агентом."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.enums import ChatAction
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot.config import Settings
from bot.db import Database
from bot.llm import LLMClient, LLMError

logger = logging.getLogger(__name__)

router = Router(name="client")

WELCOME_TEXT = (
    "Здравствуйте, {name}! Я виртуальный консультант. "
    "Напишите ваш вопрос — постараюсь помочь."
)
LLM_FALLBACK_TEXT = (
    "Извините, сейчас не получается подготовить ответ. "
    "Попробуйте написать ещё раз чуть позже."
)
UNSUPPORTED_TEXT = "Пока я понимаю только текстовые сообщения. Напишите, пожалуйста, вопрос текстом."
TOO_LONG_TEXT = "Сообщение слишком длинное. Пожалуйста, сократите его до 4000 символов."
MAX_INPUT_LENGTH = 4000
TELEGRAM_LIMIT = 4096


def split_text(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Делит длинный ответ на части не длиннее лимита Telegram, по возможности по переносам строк."""
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    if rest:
        parts.append(rest)
    return parts


@router.message(CommandStart())
async def cmd_start(message: Message, db: Database) -> None:
    user = message.from_user
    if user is None:
        return
    await db.upsert_client(user.id, user.username, user.full_name)
    await message.answer(WELCOME_TEXT.format(name=user.first_name or "друг"))


@router.message(Command("reset"))
async def cmd_reset(message: Message, db: Database) -> None:
    """Клиент может очистить контекст диалога."""
    user = message.from_user
    if user is None:
        return
    await db.clear_history(user.id)
    await message.answer("История диалога очищена. Можете задать новый вопрос.")


@router.message(F.text)
async def handle_client_text(
    message: Message,
    db: Database,
    llm: LLMClient,
    settings: Settings,
) -> None:
    user = message.from_user
    text = (message.text or "").strip()
    if user is None or not text:
        return
    if len(text) > MAX_INPUT_LENGTH:
        await message.answer(TOO_LONG_TEXT)
        return

    await db.upsert_client(user.id, user.username, user.full_name)
    await db.touch_client(user.id)
    await db.add_message(user.id, "user", text)

    history = await db.get_history(user.id, settings.history_limit)
    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)  # type: ignore[union-attr]

    try:
        reply = await llm.complete(history, settings.system_prompt)
    except LLMError as exc:
        logger.warning("Не удалось получить ответ LLM для %s: %s", user.id, exc)
        await message.answer(LLM_FALLBACK_TEXT)
        return

    await db.add_message(user.id, "assistant", reply)
    for part in split_text(reply):
        await message.answer(part)


@router.message()
async def handle_unsupported(message: Message) -> None:
    await message.answer(UNSUPPORTED_TEXT)
