import discord
from discord import app_commands
from discord.ext import commands
import logging
import time
import asyncio
import aiohttp
import pymongo
from pymongo.errors import PyMongoError

from utils.riot_client import riot_client
from utils.interactions import gateway_latency_ms, log_interaction_timing, run_with_defer_fallback
from db import users, verifications
from config import PLATFORM_MAP

logger = logging.getLogger("LinkingCog")

STARTER_ICON_NAMES: dict[int, str] = {
    1: "Blue Minion Hammer Time Icon",
    2: "Blue Cannon Minion Icon",
    3: "Blue Minion Caster Icon",
    4: "Blue Mountain Icon",
    5: "Blue Super Minion Icon",
    6: "Ole Paw Icon",
    7: "Debonair Rose Icon",
    8: "Ancient Golem Icon",
    9: "Daggers Icon",
    10: "Winged Sword Icon",
    11: "Lizard Elder Icon",
    12: "Fully Stacked Mejai's Icon",
    13: "Red Cannon Minion Icon",
    14: "Red Siege Minion Icon",
    15: "Red Bruiser Minion Icon",
    16: "Red Caster Minion Icon",
    17: "Red Super Minion Icon",
    18: "Mix Mix Icon",
    19: "Targon Icon",
    20: "Shurima Icon",
    21: "Tree of Life Icon",
    22: "Revive Icon",
    23: "Lil' Sprout Icon",
    24: "Spike Shield Icon",
    25: "Level One Critter Icon",
    26: "Level Two Critter Icon",
    27: "Wraith Icon",
    28: "Tibbers Icon",
}


def _account_display(acc: dict) -> str:
    return acc.get("display") or f"{acc.get('game_name', 'Unknown')}#{acc.get('tag_line', '')}"


class VerificationView(discord.ui.View):
    """Interactive button view to start the background verification."""
    def __init__(self, cog: "Linking", user_id: int, challenge_id: str):
        super().__init__(timeout=600)  # 10 minute timeout
        self.cog = cog
        self.user_id = user_id
        self.challenge_id = challenge_id
        self._started = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("❌ This verification belongs to another user.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Done - Start Verification", style=discord.ButtonStyle.success, emoji="✅")
    async def done_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self._started:
            return await interaction.response.defer()
        self._started = True
        self.stop()
        self.clear_items()
        
        embed = interaction.message.embeds[0]
        
        # Remove the old instructions once they click Done
        if embed.description and "Once changed, click **Done**" in embed.description:
            embed.description = embed.description.split("Once changed, click **Done**")[0].strip()
            
        embed.color = discord.Color.gold()
        
        now = time.time()
        first_check_stamp = int(now + 30)
        
        embed.add_field(
            name="⏳ Verification Pending", 
            value=f"Waiting for Riot to update...\n\n🔄 **First check <t:{first_check_stamp}:R>... (Attempt 1/3)**", 
            inline=False
        )
        
        await interaction.response.edit_message(embed=embed, view=self)
        self.cog.start_background_poll(interaction, interaction.user.id, self.challenge_id, embed)


class Linking(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.ddragon_version = "16.24.1"  # Fallback just in case the API is down
        self.active_polls: dict[int, asyncio.Task] = {}

    async def cog_load(self):
        """Fetches the latest DataDragon version on startup without blocking on CommunityDragon."""
        timeout = aiohttp.ClientTimeout(total=5)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get("https://ddragon.leagueoflegends.com/api/versions.json") as resp:
                    if resp.status == 200:
                        versions = await resp.json()
                        if versions:
                            self.ddragon_version = versions[0]
                            logger.info(f"Loaded DataDragon version for icons: {self.ddragon_version}")
        except Exception as e:
            logger.error(f"Failed to initialize LinkingCog metadata: {e}")

    async def cog_unload(self):
        for task in list(self.active_polls.values()):
            task.cancel()
        self.active_polls.clear()

    def get_icon_name(self, icon_id: int) -> str:
        return STARTER_ICON_NAMES.get(icon_id, f"Starter Icon #{icon_id}")

    def cancel_active_poll(self, user_id: int):
        old_task = self.active_polls.pop(user_id, None)
        if old_task and not old_task.done():
            old_task.cancel()

    def start_background_poll(self, interaction: discord.Interaction, user_id: int, challenge_id: str, embed: discord.Embed):
        self.cancel_active_poll(user_id)
        task = asyncio.create_task(self.background_poll(interaction, user_id, challenge_id, embed))
        self.active_polls[user_id] = task

        def _cleanup(t: asyncio.Task):
            if self.active_polls.get(user_id) is t:
                self.active_polls.pop(user_id, None)

        task.add_done_callback(_cleanup)

    async def _safe_edit_response(self, interaction: discord.Interaction, **kwargs):
        try:
            await interaction.edit_original_response(**kwargs)
        except discord.HTTPException as e:
            logger.debug(f"Could not edit ephemeral verification message: {e}")

    account_group = app_commands.Group(name="account", description="Manage your linked League accounts")

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CommandOnCooldown):
            msg = f"⏳ Please wait **{error.retry_after:.0f} seconds** before starting another verification."
        else:
            logger.exception(f"Linking Cog Error: {error}")
            msg = "❌ Something went wrong while processing your request. Please try again later."

        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    async def background_poll(self, interaction: discord.Interaction, user_id: int, challenge_id: str, embed: discord.Embed):
        """Background task that polls Riot 3 times."""
        try:
            challenge = await verifications.get_challenge_by_id(challenge_id)
        except PyMongoError as e:
            logger.error(f"Background verify database error fetching challenge: {e}")
            error_embed = discord.Embed(
                title="Error",
                description="❌ A database error occurred while loading your verification challenge. Please try again later.",
                color=discord.Color.red()
            )
            return await self._safe_edit_response(interaction, embed=error_embed)

        if not challenge:
            expired_embed = discord.Embed(
                title="Verification Expired",
                description="❌ This verification challenge expired or was replaced by a newer `/account link` request. Please run `/account link` again.",
                color=discord.Color.red()
            )
            return await self._safe_edit_response(interaction, embed=expired_embed)

        for attempt in range(1, 4):
            try:
                if attempt == 1:
                    await asyncio.sleep(30)

                # Confirm the challenge wasn't cancelled while sleeping
                if not await verifications.get_challenge_by_id(challenge_id, projection={"_id": 1}):
                    return

                summoner_data = await riot_client.get_summoner_by_puuid(challenge["platform"], challenge["puuid"])
                current_icon = summoner_data.get("profileIconId")

                if current_icon == challenge["target_icon_id"]:
                    rank_result, existing_owner = await asyncio.gather(
                        riot_client.get_rank(challenge["platform"], challenge["puuid"]),
                        users.get_user_by_puuid(challenge["puuid"], projection={"_id": 1}),
                    )
                    rank_str, lp = rank_result if rank_result is not None else ("Unranked", 0)

                    display_str = f"{challenge['game_name']}#{challenge['tag_line']}"
                    account_data = {
                        "puuid": challenge["puuid"],
                        "game_name": challenge["game_name"],
                        "tag_line": challenge["tag_line"],
                        "region": challenge["region"],
                        "platform": challenge["platform"],
                        "display": display_str,
                        "last_rank": rank_str,
                        "last_lp": lp
                    }

                    # Link to the new owner BEFORE unlinking any previous owner so DB failures cannot destroy existing links
                    await users.add_account(user_id, account_data)

                    if existing_owner and str(existing_owner["_id"]) != str(user_id):
                        old_owner_id = int(existing_owner["_id"])
                        try:
                            await users.remove_account(old_owner_id, challenge["puuid"])
                            old_user = self.bot.get_user(old_owner_id) or await self.bot.fetch_user(old_owner_id)
                            if old_user:
                                steal_embed = discord.Embed(
                                    title="⚠️ Account Unlinked",
                                    description=(
                                        f"Your linked League of Legends account **{display_str}** "
                                        f"was verified and claimed by another Discord user.\n\n"
                                        f"It has been removed from your profile."
                                    ),
                                    color=discord.Color.orange()
                                )
                                await old_user.send(embed=steal_embed)
                        except (PyMongoError, discord.Forbidden, discord.HTTPException) as e:
                            logger.warning(f"Post-claim cleanup for previous owner {old_owner_id} failed: {e}")

                    try:
                        await verifications.delete_challenge(challenge["_id"])
                    except PyMongoError as e:
                        logger.warning(f"Failed to delete completed challenge {challenge['_id']}: {e}")

                    success_embed = discord.Embed(
                        title="Account Linked!",
                        description=(
                            f"✅ Successfully verified **{display_str}** ({rank_str})!\n\n"
                            f"Your account is now tracking globally.\n"
                            f"**Type `/accounts`** to view your linked profiles and manage your server-specific visibility dashboard."
                        ),
                        color=discord.Color.green()
                    )
                    await self._safe_edit_response(interaction, embed=success_embed)
                    return

                else:
                    if attempt == 3:
                        try:
                            await verifications.delete_challenge(challenge["_id"])
                        except PyMongoError as e:
                            logger.warning(f"Failed to delete timed-out challenge {challenge['_id']}: {e}")
                        fail_embed = discord.Embed(
                            title="Verification Failed",
                            description=(
                                f"❌ **Polling timeout.** We checked 3 times but Riot's servers didn't update to the correct icon.\n\n"
                                f"Please ensure you saved the profile icon change in your client and try `/account link` again later."
                            ),
                            color=discord.Color.red()
                        )
                        await self._safe_edit_response(interaction, embed=fail_embed)
                        return
                    else:
                        now = time.time()
                        next_check_stamp = int((now + 180) // 60) * 60
                        sleep_duration = max(next_check_stamp - now, 60)

                        embed.color = discord.Color.orange()
                        embed.set_field_at(
                            index=len(embed.fields) - 1,
                            name="⏳ Verification Pending",
                            value=(
                                f"⚠️ **Icon mismatch.**\n"
                                f"*Waiting for Riot's cache to clear.*\n\n"
                                f"🔄 **Checking again <t:{int(next_check_stamp)}:R>... (Attempt {attempt + 1}/3)**"
                            ),
                            inline=False
                        )
                        await self._safe_edit_response(interaction, embed=embed)

                        await asyncio.sleep(sleep_duration)

            except asyncio.CancelledError:
                raise
            except PyMongoError as e:
                logger.error(f"Background verify database error: {e}")
                error_embed = discord.Embed(
                    title="Error",
                    description="❌ A database error occurred while saving your linked account. Please try again later.",
                    color=discord.Color.red()
                )
                await self._safe_edit_response(interaction, embed=error_embed)
                return
            except Exception as e:
                logger.error(f"Background verify error: {e}")
                if attempt == 3:
                    error_embed = discord.Embed(
                        title="Error",
                        description="❌ A network error occurred while talking to Riot's servers. Please try again later.",
                        color=discord.Color.red()
                    )
                    await self._safe_edit_response(interaction, embed=error_embed)
                    return
                else:
                    await asyncio.sleep(180)

    @account_group.command(name="link", description="Link a League of Legends account to your Discord")
    @app_commands.describe(riot_id="Your Riot ID (e.g. Faker#SKT)", region="Your region")
    @app_commands.choices(region=[
        app_commands.Choice(name="NA (North America)", value="na"),
        app_commands.Choice(name="EUW (Europe West)", value="euw"),
        app_commands.Choice(name="EUNE (Europe Nordic & East)", value="eune"),
        app_commands.Choice(name="KR (Korea)", value="kr"),
        app_commands.Choice(name="JP (Japan)", value="jp"),
        app_commands.Choice(name="OCE (Oceania)", value="oce"),
        app_commands.Choice(name="BR (Brazil)", value="br"),
        app_commands.Choice(name="LAS (Latin America South)", value="las"),
        app_commands.Choice(name="LAN (Latin America North)", value="lan"),
        app_commands.Choice(name="TR (Turkey)", value="tr"),
        app_commands.Choice(name="RU (Russia)", value="ru"),
        app_commands.Choice(name="ME (Middle East)", value="me"),
        app_commands.Choice(name="PH (Philippines)", value="ph"),
        app_commands.Choice(name="SG (Singapore/Malaysia/Indonesia)", value="sg"),
        app_commands.Choice(name="TW (Taiwan/Hong Kong/Macao)", value="tw"),
        app_commands.Choice(name="TH (Thailand)", value="th"),
        app_commands.Choice(name="VN (Vietnam)", value="vn"),
    ])
    @app_commands.checks.cooldown(1, 60.0, key=lambda i: i.user.id) 
    async def link(self, interaction: discord.Interaction, riot_id: str, region: app_commands.Choice[str]):
        started = time.perf_counter()
        gw_ms = gateway_latency_ms(interaction)

        if "#" not in riot_id:
            await interaction.response.send_message(
                "❌ Invalid Riot ID format. Please use `Name#Tag`.", ephemeral=True
            )
            log_interaction_timing("/account link", interaction, started, gw_ms, deferred=False)
            return

        game_name, tag_line = riot_id.split("#", 1)
        game_name = game_name.strip()
        tag_line = tag_line.strip()
        if not game_name or not tag_line:
            await interaction.response.send_message(
                "❌ Invalid Riot ID format. Both name and tag are required (e.g. `Faker#SKT`).",
                ephemeral=True,
            )
            log_interaction_timing("/account link", interaction, started, gw_ms, deferred=False)
            return

        await interaction.response.defer(ephemeral=True)

        reg_val = region.value
        platform = PLATFORM_MAP.get(reg_val)

        try:
            MAX_ACCOUNTS = 15
            user_res, puuid_res = await asyncio.gather(
                users.get_user(interaction.user.id, projection={"accounts.puuid": 1}),
                riot_client.get_puuid("euw", game_name, tag_line, interactive=True),
                return_exceptions=True,
            )

            if isinstance(user_res, Exception):
                raise user_res
            user_doc = user_res
            existing_accounts = user_doc.get("accounts", []) if user_doc else []
            if len(existing_accounts) >= MAX_ACCOUNTS:
                await interaction.followup.send(
                    f"❌ You have reached the maximum limit of **{MAX_ACCOUNTS}** linked accounts. "
                    f"Please use `/account remove` to unbind an old account before adding a new one.",
                    ephemeral=True,
                )
                log_interaction_timing("/account link", interaction, started, gw_ms, deferred=True)
                return

            if isinstance(puuid_res, Exception):
                raise puuid_res
            puuid = puuid_res

            if any(acc.get("puuid") == puuid for acc in existing_accounts):
                await interaction.followup.send("✅ You have already linked this account!", ephemeral=True)
                log_interaction_timing("/account link", interaction, started, gw_ms, deferred=True)
                return

            try:
                summoner_data = await riot_client.get_summoner_by_puuid(platform, puuid, interactive=True)
            except Exception as e:
                logger.warning(f"PUUID found, but error on regional platform {platform}: {e}")
                await interaction.followup.send(
                    f"❌ We found **{game_name}#{tag_line}**, but they don't seem to have a League of Legends profile in the **{region.name}** region. "
                    f"Did you select the wrong region?",
                    ephemeral=True,
                )
                log_interaction_timing("/account link", interaction, started, gw_ms, deferred=True)
                return

            notice_text = ""
            self.cancel_active_poll(interaction.user.id)
            current_icon = summoner_data.get("profileIconId") if isinstance(summoner_data, dict) else None
            deleted_count, target_icon, challenge_id = await verifications.replace_user_challenge(
                interaction.user.id, puuid, reg_val, platform, game_name, tag_line, exclude_icon=current_icon
            )
            if deleted_count > 0:
                notice_text = "⚠️ *Your previous pending verification has been cancelled.*\n\n"

            icon_name = self.get_icon_name(target_icon)
            expire_time = int(time.time()) + 600
            
            embed = discord.Embed(
                title="Account Verification Required",
                description=(
                    f"{notice_text}"
                    f"To prove you own **{game_name}#{tag_line}**, please change your League profile icon to:\n\n"
                    f"🔍 **{icon_name}**\n\n"
                    f"Once changed, click **Done** below. The bot will automatically check for updates in the background. "
                    f"This challenge expires <t:{expire_time}:R>."
                ),
                color=discord.Color.blue()
            )
            embed.set_thumbnail(url=f"https://ddragon.leagueoflegends.com/cdn/{self.ddragon_version}/img/profileicon/{target_icon}.png")
            
            view = VerificationView(self, interaction.user.id, challenge_id)
            await interaction.followup.send(embed=embed, view=view, ephemeral=True)
            log_interaction_timing("/account link", interaction, started, gw_ms, deferred=True)
            
        except PyMongoError as e:
            logger.error(f"Database error during /account link for {riot_id}: {e}")
            await interaction.followup.send("❌ A database error occurred. Please try again later.", ephemeral=True)
        except Exception as e:
            logger.error(f"Link error for {riot_id}: {e}")
            await interaction.followup.send("❌ Could not find that Riot ID. Make sure it's spelled correctly and the region is right.", ephemeral=True)


    @account_group.command(name="remove", description="Unlink a League account and delete its saved data")
    @app_commands.describe(account="Select the account to remove")
    async def remove(self, interaction: discord.Interaction, account: str):
        started = time.perf_counter()
        gw_ms = gateway_latency_ms(interaction)

        (had_accounts, target_acc), deferred = await run_with_defer_fallback(
            interaction,
            users.delete_account(interaction.user.id, account),
            ephemeral=True,
        )

        if not had_accounts:
            msg = "❌ You don't have any linked accounts."
            if deferred:
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
            log_interaction_timing("/account remove", interaction, started, gw_ms, deferred=deferred)
            return

        if not target_acc:
            msg = "❌ Could not find that account. Please select one from the autocomplete list."
            if deferred:
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
            log_interaction_timing("/account remove", interaction, started, gw_ms, deferred=deferred)
            return

        embed = discord.Embed(
            title="Account Removed",
            description=f"✅ Successfully removed **{_account_display(target_acc)}** from your linked accounts and deleted its saved data.",
            color=discord.Color.green()
        )
        if deferred:
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
        log_interaction_timing("/account remove", interaction, started, gw_ms, deferred=deferred)

    @remove.autocomplete("account")
    async def autocomplete_account(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        try:
            with pymongo.timeout(2.0):
                user_doc = await users.get_user(
                    interaction.user.id,
                    projection={
                        "_id": 0,
                        "accounts.puuid": 1,
                        "accounts.display": 1,
                        "accounts.game_name": 1,
                        "accounts.tag_line": 1,
                    },
                )
        except PyMongoError:
            return []

        if not user_doc or not user_doc.get("accounts"):
            return []
            
        choices = []
        seen = set()
        for acc in user_doc["accounts"]:
            puuid = acc.get("puuid")
            if not puuid or puuid in seen:
                continue
            seen.add(puuid)
            disp = _account_display(acc)
            if current.lower() in disp.lower():
                choices.append(app_commands.Choice(name=disp[:100], value=puuid))
                
        return choices[:25]


async def setup(bot):
    await bot.add_cog(Linking(bot))