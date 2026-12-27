"""Точка входа: запуск бота, базы данных и планировщика."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties

from bot.config import get_settings
from bot.db import Database
from bot.handlers import admin, client
from bot.llm import LLMClient
from bot.scheduler import setup_scheduler

logger = logging.getLogger(__name__)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = get_settings()
    settings.ensure_data_dir()

    db = Database(settings.db_path)
    await db.init()

    llm = LLMClient(
        api_key=settings.llm_api_key,
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        timeout=settings.llm_timeout_seconds,
    )
    bot = Bot(token=settings.bot_token, default=DefaultBotProperties(parse_mode=None))

    dp = Dispatcher()
    dp["db"] = db
    dp["llm"] = llm
    dp["settings"] = settings
    # Админ-роутер первым: команды администратора не должны попадать в диалог с LLM.
    dp.include_router(admin.router)
    dp.include_router(client.router)

    scheduler = setup_scheduler(bot, db, settings)
    scheduler.start()
    logger.info(
        "Бот запущен. Администраторов: %d. Касание через %.1f ч бездействия.",
        len(settings.admin_ids),
        settings.followup_delay_hours,
    )

    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        scheduler.shutdown(wait=False)
        await llm.close()
        await db.close()
        await bot.session.close()
        logger.info("Бот остановлен.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
