import asyncio
import logging
import signal
from config import settings
from bot import LeagueTrackerBot

def setup_logging():
    logging.basicConfig(
        level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

async def main():
    setup_logging()
    bot = LeagueTrackerBot()
    loop = asyncio.get_running_loop()
    close_task: asyncio.Task | None = None

    def _handle_sigterm():
        nonlocal close_task
        if close_task is None or close_task.done():
            close_task = loop.create_task(bot.close())

    try:
        loop.add_signal_handler(signal.SIGTERM, _handle_sigterm)
    except NotImplementedError:
        pass

    try:
        async with bot:
            await bot.start(settings.DISCORD_TOKEN)
    finally:
        if close_task is not None:
            await close_task

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass