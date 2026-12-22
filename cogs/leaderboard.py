import discord
from discord import app_commands
from discord.ext import commands, tasks
import asyncio
import logging
import time

from db.mongo import users_collection, members_collection
from db import users
from utils.riot_client import riot_client
from utils.helpers import get_rank_value, format_rank_string
from utils.interactions import gateway_latency_ms, log_interaction_timing, run_with_defer_fallback

logger = logging.getLogger("LeaderboardCog")


class Leaderboard(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.update_leaderboard.start()

    def cog_unload(self):
        self.update_leaderboard.cancel()

    @tasks.loop(hours=12)
    async def update_leaderboard(self):
        """Update user ranks and LP in the database."""
        try:
            await users.finish_pending_deletions()
        except Exception:
            logger.exception("Could not finish pending account deletions; will retry next cycle.")

        try:
            # Materialize snapshot before Riot I/O so MongoDB cursor cannot time out
            all_users = await users_collection.find(
                {"accounts.0": {"$exists": True}},
                {
                    "accounts.puuid": 1,
                    "accounts.platform": 1,
                    "accounts.display": 1,
                    "accounts.game_name": 1,
                    "accounts.tag_line": 1,
                    "accounts.last_rank": 1,
                    "accounts.last_lp": 1,
                },
            ).to_list(length=None)

            sem = asyncio.Semaphore(8)

            async def _refresh_account(discord_id_str: str, acc: dict):
                puuid = acc.get("puuid")
                platform = acc.get("platform")
                if not puuid or not platform:
                    return None

                async with sem:
                    acc_res, rank_res = await asyncio.gather(
                        riot_client.get_account_by_puuid(platform, puuid),
                        riot_client.get_rank(platform, puuid),
                        return_exceptions=True,
                    )

                if isinstance(acc_res, Exception):
                    logger.error(f"Error checking Riot ID for {puuid}: {acc_res}")
                elif acc_res:
                    new_game_name = acc_res.get("gameName")
                    new_tag_line = acc_res.get("tagLine")
                    if new_game_name and new_tag_line:
                        new_display = f"{new_game_name}#{new_tag_line}"
                        old_display = acc.get("display") or (
                            f"{acc.get('game_name')}#{acc.get('tag_line')}"
                            if acc.get("game_name") and acc.get("tag_line")
                            else None
                        )
                        if (
                            old_display
                            and old_display not in ("Unknown#", "Unknown#0000")
                            and old_display != new_display
                        ):
                            self.bot.dispatch(
                                "league_name_change",
                                discord_id_str,
                                puuid,
                                old_display,
                                new_game_name,
                                new_tag_line,
                                new_display,
                            )

                if isinstance(rank_res, Exception):
                    logger.error(f"Error updating rank for {puuid}: {rank_res}")
                    return None
                if rank_res is not None:
                    rank, lp = rank_res
                    old_rank = acc.get("last_rank") or "Unranked"
                    old_lp = int(acc.get("last_lp") or 0)
                    if rank != old_rank or lp != old_lp:
                        return (discord_id_str, puuid, rank, lp)
                return None

            tasks_list = [
                _refresh_account(str(user["_id"]), acc)
                for user in all_users
                for acc in user.get("accounts", [])
            ]
            if not tasks_list:
                return

            results = await asyncio.gather(*tasks_list)
            rank_updates = [r for r in results if r is not None]
            if rank_updates:
                await users.bulk_update_account_ranks(rank_updates)
        except Exception:
            logger.exception("Unhandled error in update_leaderboard; will retry next cycle.")

    @update_leaderboard.before_loop
    async def before_update_leaderboard(self):
        await self.bot.wait_until_ready()
        # Stagger slightly after boot so spectator_poll and update_leaderboard don't stampede simultaneously
        await asyncio.sleep(30)

    class RankPaginationView(discord.ui.View):
        def __init__(
            self,
            cog: "Leaderboard",
            rank_data: list[dict],
            current_page: int,
            total_pages: int,
        ):
            super().__init__(timeout=60)
            self.cog = cog
            self.rank_data = rank_data
            self.current_page = current_page
            self.total_pages = total_pages
            self.message: discord.Message | None = None
            self.interaction: discord.Interaction | None = None

            self.prev_button = discord.ui.Button(
                style=discord.ButtonStyle.secondary,
                label="◀️ Previous",
                disabled=(current_page == 0),
            )
            self.next_button = discord.ui.Button(
                style=discord.ButtonStyle.secondary,
                label="Next ▶️",
                disabled=(current_page >= total_pages - 1),
            )

            self.prev_button.callback = self.on_prev
            self.next_button.callback = self.on_next

            self.add_item(self.prev_button)
            self.add_item(self.next_button)

        async def interaction_check(
            self, interaction: discord.Interaction
        ) -> bool:
            return True

        def _sync_buttons(self):
            self.prev_button.disabled = self.current_page <= 0
            self.next_button.disabled = self.current_page >= self.total_pages - 1

        async def on_prev(self, interaction: discord.Interaction):
            if self.current_page <= 0:
                return await interaction.response.defer()
            self.current_page -= 1
            await self._update(interaction)

        async def on_next(self, interaction: discord.Interaction):
            if self.current_page >= self.total_pages - 1:
                return await interaction.response.defer()
            self.current_page += 1
            await self._update(interaction)

        async def _update(self, interaction: discord.Interaction):
            self._sync_buttons()
            embed = self.cog.build_rank_page_embed(
                interaction, self.rank_data, self.current_page, self.total_pages
            )
            await interaction.response.edit_message(embed=embed, view=self)

        async def on_timeout(self):
            for child in self.children:
                if isinstance(child, discord.ui.Button):
                    child.disabled = True
            try:
                if self.message is not None:
                    await self.message.edit(view=self)
                elif self.interaction is not None:
                    await self.interaction.edit_original_response(view=self)
            except discord.HTTPException:
                pass

    # ───────────────────────── Rank leaderboard ─────────────────────────

    @app_commands.command(name="leaderboard", description="Show the rank leaderboard for this server.")
    @app_commands.guild_only()
    async def leaderboard(self, interaction: discord.Interaction):
        """Show rank leaderboard."""
        started = time.perf_counter()
        gw_ms = gateway_latency_ms(interaction)

        if not interaction.guild:
            return await interaction.response.send_message(
                "This command can only be used in a server.", ephemeral=True
            )

        guild_id_str = str(interaction.guild.id)
        guild_member_ids = [str(m.id) for m in interaction.guild.members if not m.bot]
        if not guild_member_ids:
            await interaction.response.send_message("No valid ranked accounts found to display.")
            log_interaction_timing("/leaderboard", interaction, started, gw_ms, deferred=False)
            return

        users_query: dict = {"accounts.0": {"$exists": True}}
        if len(guild_member_ids) <= 2000:
            users_query["_id"] = {"$in": guild_member_ids}

        async def _load_leaderboard():
            return await asyncio.gather(
                members_collection.find(
                    {"guild_id": guild_id_str},
                    {"_id": 0, "discord_id": 1, "enabled": 1, "account_visibility": 1},
                ).to_list(length=None),
                users_collection.find(
                    users_query,
                    {
                        "accounts.puuid": 1,
                        "accounts.last_rank": 1,
                        "accounts.last_lp": 1,
                        "accounts.region": 1,
                        "accounts.display": 1,
                    },
                ).to_list(length=None),
            )

        (server_members, all_users), deferred = await run_with_defer_fallback(
            interaction,
            _load_leaderboard(),
            thinking=True,
        )

        member_settings_map = {
            str(m["discord_id"]): m for m in server_members if m.get("discord_id") is not None
        }

        rank_data: list[dict] = []

        for user in all_users:
            discord_id = str(user["_id"])

            member = interaction.guild.get_member(int(discord_id))
            if not member or member.bot:
                continue

            member_setting = member_settings_map.get(discord_id)
            if member_setting and not member_setting.get("enabled", True):
                continue

            display_name = member.display_name
            account_visibility = (member_setting.get("account_visibility") or {}) if member_setting else {}

            highest_rank = None
            highest_value = -1
            highest_acc = None

            for acc in user.get("accounts", []):
                puuid = acc.get("puuid")

                is_visible = account_visibility.get(puuid, True)
                if not is_visible:
                    continue

                rank = acc.get("last_rank") or "Unranked"
                lp = int(acc.get("last_lp") or 0)
                value = self.rank_to_value(rank, lp)
                if value > highest_value:
                    highest_value = value
                    highest_rank = rank
                    highest_acc = acc

            if highest_acc:
                tier = (
                    highest_rank.split()[0].title()
                    if highest_rank and highest_rank.lower() != "unranked"
                    else "Unranked"
                )

                rank_data.append(
                    {
                        "discord_id": discord_id,
                        "display_name": display_name,
                        "rank": highest_rank,
                        "tier": tier,
                        "lp": int(highest_acc.get("last_lp") or 0),
                        "rank_value": highest_value,
                        "region": highest_acc.get("region", "").upper(),
                        "display": highest_acc.get("display", "Unknown"),
                    }
                )

        if not rank_data:
            msg = "No valid ranked accounts found to display."
            if deferred:
                await interaction.followup.send(msg)
            else:
                await interaction.response.send_message(msg)
            log_interaction_timing("/leaderboard", interaction, started, gw_ms, deferred=deferred)
            return

        rank_data.sort(key=lambda x: x["rank_value"], reverse=True)

        page = 0
        embed, view = self.create_rank_page(interaction, rank_data, page)

        if view is None:
            if deferred:
                await interaction.followup.send(embed=embed)
            else:
                await interaction.response.send_message(embed=embed)
        else:
            if deferred:
                message = await interaction.followup.send(embed=embed, view=view)
                view.message = message
            else:
                await interaction.response.send_message(embed=embed, view=view)
                view.interaction = interaction

        log_interaction_timing("/leaderboard", interaction, started, gw_ms, deferred=deferred)

    def build_rank_page_embed(
        self,
        interaction: discord.Interaction,
        rank_data: list[dict],
        page: int,
        total_pages: int,
    ) -> discord.Embed:
        items_per_page = 10
        page = max(0, min(page, total_pages - 1))
        start_idx = page * items_per_page
        end_idx = min(start_idx + items_per_page, len(rank_data))
        page_items = rank_data[start_idx:end_idx]

        emoji_map = getattr(self.bot, "app_emojis", {})

        embed = discord.Embed(
            title="Rank Leaderboard",
            description=f"Highest ranked accounts\nPage {page + 1}/{total_pages}",
            color=discord.Color.blue(),
        )

        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        current_tier = None

        for i, data in enumerate(page_items):
            position = start_idx + i + 1

            member = (
                interaction.guild.get_member(int(data["discord_id"]))
                if interaction.guild
                else None
            )
            name = member.display_name if member else data["display_name"]

            tier = data["tier"]
            tier_emoji = emoji_map.get(tier, "")

            if tier != current_tier:
                header_emoji = tier_emoji or "•"
                embed.add_field(
                    name=f"{header_emoji} {tier} {header_emoji}",
                    value="\u200b",
                    inline=False,
                )
                current_tier = tier

            medal = medals.get(position, "")
            rank_str = data["rank"]
            lp = data["lp"]
            region = data["region"]
            display = data["display"]

            name_line = (
                f"{medal} **{position}. {name}**"
                if medal
                else f"**{position}. {name}**"
            )
            formatted_rank = format_rank_string(rank_str, lp, emoji_map, include_lp_for_non_apex=True)
            detail_line = f"{formatted_rank} • {display} ({region})"

            embed.add_field(
                name=name_line,
                value=detail_line,
                inline=False,
            )

        if total_pages > 1:
            embed.set_footer(text="Use the buttons below to navigate pages.")
        return embed

    def create_rank_page(
        self,
        interaction: discord.Interaction,
        rank_data: list[dict],
        page: int = 0,
    ):
        """Create a page of the rank leaderboard."""
        items_per_page = 10
        total_pages = max(
            1, (len(rank_data) + items_per_page - 1) // items_per_page
        )
        page = max(0, min(page, total_pages - 1))

        embed = self.build_rank_page_embed(interaction, rank_data, page, total_pages)
        view = (
            self.RankPaginationView(self, rank_data, page, total_pages)
            if total_pages > 1
            else None
        )
        return embed, view

    def rank_to_value(self, rank: str | None, lp: int | None) -> int:
        """Convert rank string to numeric value for sorting."""
        return get_rank_value(rank, lp)


async def setup(bot: commands.Bot):
    await bot.add_cog(Leaderboard(bot))