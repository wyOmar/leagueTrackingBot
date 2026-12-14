import discord
from discord.ext import commands
import logging
from pathlib import Path
from utils.riot_client import riot_client
from db.mongo import client as mongo_client, setup_indexes

logger = logging.getLogger("LeagueBot")

class LeagueTrackerBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        logger.info("Setting up database indexes...")
        await setup_indexes()

        logger.info("Initializing Riot API Session...")
        await riot_client.init_session()

        logger.info("Auto-loading cogs...")
        cogs_dir = Path(__file__).resolve().parent / "cogs"
        failed_cogs = []
        for path in sorted(cogs_dir.glob("*.py")):
            if path.name.startswith("__"):
                continue
            ext = f"cogs.{path.stem}"
            try:
                await self.load_extension(ext)
                logger.info(f"Loaded extension: {ext}")
            except Exception:
                failed_cogs.append(ext)
                logger.exception(f"Failed to load extension {ext}")

        if failed_cogs:
            logger.error(
                f"Skipping global slash command sync because {len(failed_cogs)} cog(s) failed to load: {', '.join(failed_cogs)}"
            )
            return

        logger.info("Syncing slash commands...")
        try:
            synced = await self.tree.sync()
            logger.info(f"Successfully synced {len(synced)} slash commands globally.")
        except Exception:
            logger.exception("Failed to sync global commands")

    async def close(self):
        try:
            await super().close()
        finally:
            await riot_client.close()
            mongo_client.close()

    async def on_ready(self):
        logger.info(f"Logged in as {self.user} (ID: {self.user.id})")