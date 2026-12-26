"""Entry point running FastAPI and optional aiogram 3 bot polling concurrently."""

from __future__ import annotations

import asyncio
import logging

import uvicorn

from app.api import create_app
from app.bot import start_bot_polling
from app.config import Settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("starforge")


async def run() -> None:
    settings = Settings.from_env()
    app = create_app(settings)
    config = uvicorn.Config(app, host=settings.host, port=settings.port, log_level="info")
    server = uvicorn.Server(config)

    bot = None
    bot_task: asyncio.Task | None = None

    api_task = asyncio.create_task(server.serve())
    # Wait briefly for lifespan to initialize app.state.shop before starting bot polling.
    for _ in range(50):
        if hasattr(app.state, "shop"):
            break
        await asyncio.sleep(0.1)

    if settings.bot_token and hasattr(app.state, "shop"):
        logger.info("Starting aiogram 3 bot polling for @%s", settings.bot_username)
        bot, bot_task = await start_bot_polling(settings, app.state.shop)
    else:
        logger.info("BOT_TOKEN not set; running web API & Mini App only.")

    try:
        await api_task
    finally:
        if bot_task:
            bot_task.cancel()
        if bot:
            await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run())
