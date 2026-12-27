"""Планировщик автоматических касаний (follow-up) для неактивных клиентов."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from bot.config import Settings
from bot.db import Database

logger = logging.getLogger(__name__)

FOLLOWUP_JOB_ID = "followups"
SEND_DELAY_SECONDS = 0.05


async def send_followups(
    bot: Bot,
    db: Database,
    delay_hours: float,
    text: str,
    *,
    send_delay: float = SEND_DELAY_SECONDS,
) -> dict[str, int]:
    """Находит неактивных клиентов и отправляет им одно касание."""
    candidates = await db.followup_candidates(delay_hours)
    stats = {"candidates": len(candidates), "sent": 0, "blocked": 0, "failed": 0}

    for client in candidates:
        delivered = False
        try:
            await bot.send_message(client.user_id, text)
            delivered = True
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
            try:
                await bot.send_message(client.user_id, text)
                delivered = True
            except TelegramAPIError:
                stats["failed"] += 1
        except TelegramForbiddenError:
            # Клиент заблокировал бота — закрываем, чтобы не пытаться снова.
            stats["blocked"] += 1
            await db.set_status(client.user_id, "closed")
        except TelegramAPIError as exc:
            logger.warning("Касание не доставлено %s: %s", client.user_id, exc)
            stats["failed"] += 1

        if delivered:
            stats["sent"] += 1
            await db.mark_followup_sent(client.user_id)
        if send_delay:
            await asyncio.sleep(send_delay)

    if candidates:
        logger.info("Касания: %s", stats)
    return stats


def setup_scheduler(bot: Bot, db: Database, settings: Settings) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone="UTC")
    scheduler.add_job(
        send_followups,
        trigger="interval",
        minutes=settings.followup_check_interval_minutes,
        kwargs={
            "bot": bot,
            "db": db,
            "delay_hours": settings.followup_delay_hours,
            "text": settings.followup_text,
        },
        id=FOLLOWUP_JOB_ID,
        max_instances=1,
        coalesce=True,
    )
    return scheduler
