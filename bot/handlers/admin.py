"""Админ-команды: /ask, /clients, /broadcast, /status, /help_admin."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.types import Message

from bot.config import Settings
from bot.db import STATUSES, Database
from bot.llm import LLMClient, LLMError

logger = logging.getLogger(__name__)

router = Router(name="admin")

BROADCAST_DELAY_SECONDS = 0.05  # ~20 сообщений в секунду, ниже лимита Telegram (~30/с)
STATUS_LABELS = {
    "new": "новый",
    "active": "активный",
    "warm": "касание отправлено",
    "closed": "закрыт",
}

ADMIN_HELP = (
    "Команды администратора:\n"
    "/ask <вопрос> — задать вопрос LLM напрямую (без истории)\n"
    "/clients [статус] — список клиентов: new, active, warm, closed\n"
    "/broadcast <текст> — рассылка активным клиентам\n"
    "/status <user_id> <статус> — изменить статус клиента"
)


class IsAdmin(BaseFilter):
    async def __call__(self, message: Message, settings: Settings) -> bool:
        return message.from_user is not None and message.from_user.id in settings.admin_ids


router.message.filter(IsAdmin())


def command_args(command: CommandObject) -> str:
    return (command.args or "").strip()


def format_clients(clients: list[Any], counts: dict[str, int], status: str | None) -> str:
    summary = ", ".join(f"{s}: {counts.get(s, 0)}" for s in STATUSES)
    header = f"Клиенты ({status})" if status else "Все клиенты"
    lines = [f"{header}. Всего по статусам — {summary}", ""]
    if not clients:
        lines.append("Список пуст.")
    for c in clients:
        name = c.full_name or "—"
        username = f"@{c.username}" if c.username else "без username"
        last = c.last_contact_at.strftime("%d.%m.%Y %H:%M UTC")
        flag = ", касание отправлено" if c.followup_sent else ""
        lines.append(f"• {c.user_id} | {name} ({username}) | {c.status} | {last}{flag}")
    return "\n".join(lines)


async def send_broadcast(
    bot: Bot,
    recipients: list[int],
    text: str,
    *,
    delay: float = BROADCAST_DELAY_SECONDS,
) -> dict[str, int]:
    """Отправляет текст получателям с паузой между сообщениями и считает результат."""
    stats = {"total": len(recipients), "sent": 0, "blocked": 0, "failed": 0}
    for user_id in recipients:
        try:
            await bot.send_message(user_id, text)
            stats["sent"] += 1
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
            try:
                await bot.send_message(user_id, text)
                stats["sent"] += 1
            except TelegramAPIError:
                stats["failed"] += 1
        except TelegramForbiddenError:
            stats["blocked"] += 1
        except TelegramAPIError as exc:
            logger.warning("Рассылка: не доставлено %s: %s", user_id, exc)
            stats["failed"] += 1
        if delay:
            await asyncio.sleep(delay)
    return stats


@router.message(Command("help_admin"))
async def cmd_help_admin(message: Message) -> None:
    await message.answer(ADMIN_HELP)


@router.message(Command("ask"))
async def cmd_ask(message: Message, command: CommandObject, llm: LLMClient, settings: Settings) -> None:
    question = command_args(command)
    if not question:
        await message.answer("Использование: /ask <вопрос>")
        return
    try:
        answer = await llm.ask(question, settings.system_prompt)
    except LLMError as exc:
        await message.answer(f"Ошибка LLM: {exc}")
        return
    await message.answer(answer[:TELEGRAM_LIMIT])


@router.message(Command("clients"))
async def cmd_clients(message: Message, command: CommandObject, db: Database) -> None:
    status = command_args(command).lower() or None
    if status is not None and status not in STATUSES:
        await message.answer(f"Неизвестный статус. Допустимые: {', '.join(STATUSES)}")
        return
    clients = await db.list_clients(status=status, limit=50)
    counts = await db.count_by_status()
    await message.answer(format_clients(clients, counts, status)[:TELEGRAM_LIMIT])


@router.message(Command("broadcast"))
async def cmd_broadcast(message: Message, command: CommandObject, db: Database, bot: Bot) -> None:
    text = command_args(command)
    if not text:
        await message.answer("Использование: /broadcast <текст>")
        return
    if len(text) > TELEGRAM_LIMIT:
        await message.answer("Текст рассылки длиннее 4096 символов.")
        return
    recipients = await db.broadcast_recipients()
    if not recipients:
        await message.answer("Нет активных клиентов для рассылки.")
        return
    await message.answer(f"Начинаю рассылку: {len(recipients)} получателей…")
    stats = await send_broadcast(bot, recipients, text)
    await message.answer(
        "Рассылка завершена.\n"
        f"Получателей: {stats['total']}\n"
        f"Доставлено: {stats['sent']}\n"
        f"Заблокировали бота: {stats['blocked']}\n"
        f"Ошибок: {stats['failed']}"
    )


@router.message(Command("status"))
async def cmd_status(message: Message, command: CommandObject, db: Database) -> None:
    parts = command_args(command).split()
    if len(parts) != 2 or not parts[0].lstrip("-").isdigit():
        await message.answer(f"Использование: /status <user_id> <{'|'.join(STATUSES)}>")
        return
    user_id, status = int(parts[0]), parts[1].lower()
    if status not in STATUSES:
        await message.answer(f"Неизвестный статус. Допустимые: {', '.join(STATUSES)}")
        return
    if await db.get_client(user_id) is None:
        await message.answer(f"Клиент {user_id} не найден.")
        return
    await db.set_status(user_id, status)
    await message.answer(f"Статус клиента {user_id} изменён на {status} ({STATUS_LABELS[status]}).")


TELEGRAM_LIMIT = 4096
