import asyncio
import discord
from discord.ext import commands
import logging

from db import users, members
from db.mongo import guilds_collection

logger = logging.getLogger("NameTrackerCog")

class NameTracker(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_league_name_change(self, discord_id: str, puuid: str, old_display: str, new_game_name: str, new_tag_line: str, new_display: str):
        """Listens for name changes dispatched by the dashboard spectator poll."""
        logger.info(f"Name change detected for {discord_id}: {old_display} -> {new_display}")

        discord_id_int = int(discord_id)

        # 1. Update the database globally; skip announcing if another concurrent poll already updated it
        updated = await users.update_account_name(discord_id_int, puuid, new_game_name, new_tag_line, new_display)
        if not updated:
            return

        # 2. Filter in memory to guilds this user actually belongs to
        member_guild_ids = [str(g.id) for g in self.bot.guilds if g.get_member(discord_id_int)]
        if not member_guild_ids:
            return

        query = {
            "_id": {"$in": member_guild_ids},
            "announcement_channel_id": {"$ne": None},
            "announce_name_changes": {"$ne": False},
        }
        guild_configs = await guilds_collection.find(
            query, {"announcement_channel_id": 1}
        ).to_list(length=None)
        if not guild_configs:
            return

        # Batch per-guild member visibility checks in 1 DB round-trip
        doc_ids = [f"{int(gc['_id'])}_{discord_id_int}" for gc in guild_configs]
        member_settings_map = await members.get_settings_bulk(doc_ids)

        user = self.bot.get_user(discord_id_int)
        user_mention = user.mention if user else f"<@{discord_id}>"
        embed = discord.Embed(
            title="📝 Name Change Detected",
            description=f"{user_mention} has changed their League of Legends name!",
            color=discord.Color.gold(),
        )
        embed.add_field(name="Old Name", value=f"~~{old_display}~~", inline=True)
        embed.add_field(name="New Name", value=f"**{new_display}**", inline=True)
        embed.set_footer(text="FeedWatch")

        target_channels = []
        for guild_config in guild_configs:
            guild_id = int(guild_config["_id"])
            channel = self.bot.get_channel(guild_config["announcement_channel_id"])
            if not channel or not channel.guild.get_member(discord_id_int):
                continue

            member_setting = member_settings_map.get(f"{guild_id}_{discord_id_int}")
            if member_setting:
                if not member_setting.get("enabled", True):
                    continue
                if not (member_setting.get("account_visibility") or {}).get(puuid, True):
                    continue

            target_channels.append(channel)

        async def _send(channel):
            try:
                await channel.send(embed=embed)
            except (discord.Forbidden, discord.HTTPException) as e:
                logger.warning(f"NameTracker: Failed to post in channel {channel.id}: {e}")

        if target_channels:
            await asyncio.gather(*(_send(ch) for ch in target_channels))

async def setup(bot: commands.Bot):
    await bot.add_cog(NameTracker(bot))