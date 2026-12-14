import discord
from discord.ext import commands
import logging

from db import users, guilds, members

logger = logging.getLogger("MembershipCog")

class Membership(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild):
        logger.info(f"Joined new guild: {guild.name} ({guild.id})")

        # 1. Initialize default guild config only if none exists (never overwrite existing config on re-invite)
        await guilds.ensure_config(guild.id)

        # 2. Find a suitable channel to send the welcome message
        target_channel = None
        
        def _can_send_embed(ch: discord.abc.GuildChannel) -> bool:
            perms = ch.permissions_for(guild.me)
            return perms.view_channel and perms.send_messages and perms.embed_links

        # First choice: The server's designated system messages channel
        if guild.system_channel and _can_send_embed(guild.system_channel):
            target_channel = guild.system_channel
        else:
            # Fallback: The first text channel we have permission to type and embed in
            for channel in guild.text_channels:
                if _can_send_embed(channel):
                    target_channel = channel
                    break

        # If we somehow have zero permissions to speak anywhere, just silently abort
        if not target_channel:
            logger.warning(f"Joined {guild.name} but found no channel to send the welcome message.")
            return

        # 3. Build the Welcome Embed
        embed = discord.Embed(
            title="👋 Thanks for adding FeedWatch!",
            description=(
                "I'm a bot that tracks League of Legends matches for your server members in real-time!\n\n"
                "**⚠️ I need to be configured before I can do anything.**"
            ),
            color=discord.Color.blurple()
        )
        
        if self.bot.user.avatar:
            embed.set_thumbnail(url=self.bot.user.avatar.url)

        embed.add_field(
            name="👑 For Server Admins",
            value="Please run the `/admin` command to set up your dashboard and match announcement channels.",
            inline=False
        )
        embed.add_field(
            name="🎮 For Players",
            value="Type `/account link` to link your Riot username so that I can track your games.",
            inline=False
        )

        embed.add_field(
            name="🛠️ Beta & Support",
            value=(
                "I'm currently in active development! Join the Support Server below for:\n"
                "• **Patch Notes & Updates**\n"
                "• **Feature Requests & Feedback**\n"
                "• **Bug Reports**"
            ),
            inline=False
        )

        # 5. Send
        try:
            await target_channel.send(
                content="**Need help? Join the Support Server:** https://discord.gg/ghyTQPPqEP", 
                embed=embed
            )
        except Exception as e:
            logger.error(f"Failed to send welcome message in {guild.name}: {e}")

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        # Ignore other bots
        if member.bot:
            return

        # Check if they have a global profile
        udata = await users.get_user(member.id)
        if not udata:
            return

        accounts = udata.get("accounts", [])
        if not accounts:
            return

        # Tracking is enabled by default in all servers; only DM if they had previously paused tracking here
        member_config = await members.get_settings(member.guild.id, member.id)
        if member_config.get("enabled", True):
            return

        # Build account list for the DM
        lines = []
        for acc in accounts:
            disp = acc.get("display") or f"{acc.get('game_name', 'Unknown')}#{acc.get('tag_line', '')}"
            lines.append(f"• **{disp}**")

        embed = discord.Embed(
            title=f"Welcome back to {member.guild.name}!",
            description=(
                f"We noticed you have linked Riot account(s) with **{self.bot.user.name}**, "
                f"and your server tracking is currently **paused** for **{member.guild.name}**.\n\n"
                f"If you'd like to show up on the dashboard and have your games announced here again, "
                f"you can turn tracking back on anytime."
            ),
            color=discord.Color.blue()
        )
        embed.add_field(
            name="Your Linked Accounts", 
            value="\n".join(lines), 
            inline=False
        )
        embed.add_field(
            name="How to Re-enable",
            value=f"Type the `/accounts` command inside **{member.guild.name}** to open your dashboard and turn on Server Tracking.",
            inline=False
        )

        # Attempt to DM the user, silently ignore if their DMs are closed
        try:
            await member.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException):
            logger.debug(f"Could not send join DM to {member.id}.")

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.bot:
            return

        # Check if they had a global profile
        udata = await users.get_user(member.id)
        if not udata:
            return

        accounts = udata.get("accounts", [])
        if not accounts:
            return

        # Respect server opt-outs and per-account visibility flags
        member_config = await members.get_settings(member.guild.id, member.id)
        if not member_config.get("enabled", True):
            return

        account_visibility = member_config.get("account_visibility") or {}
        visible_accounts = [
            acc for acc in accounts
            if account_visibility.get(acc.get("puuid"), True)
        ]
        if not visible_accounts:
            return

        # Announce departure in the guild's designated channel
        config = await guilds.get_config(member.guild.id)
        channel_id = config.get("announcement_channel_id")

        if channel_id:
            channel = member.guild.get_channel(channel_id)
            if channel:
                lines = []
                for acc in visible_accounts:
                    disp = acc.get("display") or f"{acc.get('game_name', 'Unknown')}#{acc.get('tag_line', '')}"
                    rank = acc.get("last_rank", "Unranked")
                    lp = acc.get("last_lp", 0)
                    rank_text = "Unranked" if not rank or rank == "Unranked" else f"{rank} {lp}LP"
                    lines.append(f"• {disp} — {rank_text}")

                embed = discord.Embed(
                    title="Member Left",
                    description=(
                        f"User **{member.display_name}** (`{member.id}`) has left the server.\n"
                        f"They had the following linked Riot account{'s' if len(lines) > 1 else ''}:"
                    ),
                    color=discord.Color.orange(),
                    timestamp=discord.utils.utcnow()
                )
                embed.add_field(
                    name="Linked Riot Accounts",
                    value="\n".join(lines)[:1024],
                    inline=False
                )
                embed.set_footer(text="Member Tracker")

                try:
                    await channel.send(embed=embed)
                except (discord.Forbidden, discord.HTTPException) as e:
                    logger.warning(f"MembershipCog: Failed to send leave message in channel {channel_id}: {e}")

async def setup(bot: commands.Bot):
    await bot.add_cog(Membership(bot))