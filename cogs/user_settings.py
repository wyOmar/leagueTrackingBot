import asyncio
import discord
from discord import app_commands
from discord.ext import commands
import logging
import time
from urllib.parse import quote

from db import users, members, guilds 
from utils.helpers import get_rank_value, format_rank_string
from utils.interactions import gateway_latency_ms, log_interaction_timing, run_with_defer_fallback

logger = logging.getLogger("UserSettingsCog")


def build_settings_embed(user: discord.User, guild_name: str, is_tracked: bool, user_accounts: list, account_visibility: dict, guild_config: dict, emoji_map: dict) -> discord.Embed:
    """Builds the user's personal settings dashboard, including their profile picture."""
    
    dash_id = guild_config.get('dashboard_channel_id')
    ann_id = guild_config.get('announcement_channel_id')
    
    dash_str = f"<#{dash_id}>" if dash_id else "the dashboard channel"
    ann_str = f"<#{ann_id}>" if ann_id else "the announcements channel"
    
    if is_tracked:
        global_status = f"🟢 **ACTIVE**\n*Your visible accounts below will be announced in {ann_str} and shown in {dash_str}.*"
        embed_color = discord.Color.green()
    else:
        global_status = "🔴 **PAUSED (Hidden)**\n*Master switch is OFF. None of your matches will be announced in this server, regardless of your account settings below.*"
        embed_color = discord.Color.red()
    
    embed = discord.Embed(
        title=f"{user.display_name}'s Settings for {guild_name}",
        description=f"Your League of Legends tracking preferences for this specific server, **{guild_name}**.\n\n",
        color=embed_color
    )
    
    embed.set_thumbnail(url=user.display_avatar.url)
    embed.add_field(name="Server Tracking Status", value=global_status, inline=False)

    if not user_accounts:
        embed.add_field(name="Linked Accounts", value="*You haven't linked any accounts yet.*", inline=False)
    else:

        sorted_accounts = sorted(
            user_accounts, 
            key=lambda x: get_rank_value(x.get("last_rank", "Unranked"), x.get("last_lp", 0)), 
            reverse=True
        )

        current_chunk = ""
        field_index = 1
        
        for acc in sorted_accounts:
            display = acc.get("display", "Unknown Account")
            puuid = acc.get("puuid")
            
            region_str = acc.get("region", "na").upper()
            gn = acc.get("game_name", "")
            tl = acc.get("tag_line", "")
            
            if gn:
                slug = f"{quote(gn)}-{quote(tl)}" if tl else quote(gn)
                opgg_url = f"https://op.gg/summoners/{acc.get('region', 'na')}/{slug}"
                display_link = f"[{display}]({opgg_url})"
            else:
                display_link = display
                
            rank_str = acc.get("last_rank", "Unranked")
            lp = acc.get("last_lp", 0)
            
            formatted_rank = format_rank_string(rank_str, lp, emoji_map, include_lp_for_non_apex=False)
            
            is_visible = account_visibility.get(puuid, True) 
            status = "👁️ Visible" if is_visible else "👻 Hidden"
            
            line_content = f"**{display_link}** ({region_str}) | {formatted_rank} — {status}"
            
            line = f"~~{line_content}~~\n" if not is_tracked else f"{line_content}\n"
            
            if len(current_chunk) + len(line) > 1000:
                field_name = "Linked Accounts" if field_index == 1 else "\u200b"
                embed.add_field(name=field_name, value=current_chunk, inline=False)
                current_chunk = line
                field_index += 1
            else:
                current_chunk += line
            
        if current_chunk:
            field_name = "Linked Accounts" if field_index == 1 else "\u200b"
            embed.add_field(name=field_name, value=current_chunk, inline=False)
        
    return embed


class AccountVisibilitySelect(discord.ui.Select):
    """Multi-select dropdown to quickly toggle specific accounts."""
    def __init__(self, user_accounts: list, account_visibility: dict):
        options = []
        seen_puuids = set()
        
        sorted_accounts = sorted(
            user_accounts, 
            key=lambda x: get_rank_value(x.get("last_rank", "Unranked"), x.get("last_lp", 0)), 
            reverse=True
        )
        
        for acc in sorted_accounts:
            puuid = acc.get("puuid")
            if not puuid or puuid in seen_puuids:
                continue
            seen_puuids.add(puuid)
            is_visible = account_visibility.get(puuid, True)
            
            options.append(discord.SelectOption(
                label=acc.get("display", "Unknown")[:100],
                value=puuid,
                description=f"Region: {acc.get('region', 'na').upper()} | Rank: {acc.get('last_rank', 'Unranked')}"[:100],
                emoji="🎮",
                default=is_visible  
            ))

        super().__init__(
            placeholder="Select which accounts to show...",
            min_values=0,
            max_values=len(options),
            options=options,
            row=1
        )

    async def callback(self, interaction: discord.Interaction):
        started = time.perf_counter()
        gw_ms = gateway_latency_ms(interaction)
        visible_puuids = set(self.values)
        visibility_map = {opt.value: (opt.value in visible_puuids) for opt in self.options}
        member_config, deferred = await run_with_defer_fallback(
            interaction,
            members.set_account_visibilities(self.view.guild_id, self.view.user.id, visibility_map),
            thinking=False,
        )
        await self.view.refresh_view(interaction, member_config, deferred=deferred)
        log_interaction_timing("accounts:visibility_select", interaction, started, gw_ms, deferred=deferred)


class UserSettingsView(discord.ui.View):
    """The interactive dashboard for user settings."""
    def __init__(
        self,
        user: discord.User,
        guild_id: int,
        guild_name: str,
        user_accounts: list,
        member_config: dict,
        guild_config: dict,
        client: discord.Client,
    ):
        super().__init__(timeout=900)
        self.user = user
        self.guild_id = guild_id
        self.guild_name = guild_name
        self.user_accounts = user_accounts
        self.guild_config = guild_config
        self.client = client
        
        self.is_tracked = member_config.get("enabled", True)
        self.account_visibility = member_config.get("account_visibility", {})
        
        self.update_global_button()
        
        valid_accounts = [acc for acc in self.user_accounts if acc.get("puuid")]
        if valid_accounts:
            self.add_item(AccountVisibilitySelect(valid_accounts, self.account_visibility))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user.id or interaction.guild_id != self.guild_id:
            await interaction.response.send_message(
                "❌ This settings panel belongs to another session. Run `/accounts` to open your own.",
                ephemeral=True,
            )
            return False
        return True

    def update_global_button(self):
        if self.is_tracked:
            self.toggle_global.label = "Server Tracking: ON"
            self.toggle_global.style = discord.ButtonStyle.green
        else:
            self.toggle_global.label = "Server Tracking: PAUSED"
            self.toggle_global.style = discord.ButtonStyle.secondary

    async def refresh_view(
        self,
        interaction: discord.Interaction,
        member_config: dict,
        *,
        deferred: bool = False,
    ):
        self.stop()
        emoji_map = getattr(self.client, "app_emojis", {})

        new_view = UserSettingsView(
            self.user,
            self.guild_id,
            self.guild_name,
            self.user_accounts,
            member_config,
            self.guild_config,
            self.client,
        )

        embed = build_settings_embed(
            self.user,
            self.guild_name,
            new_view.is_tracked,
            self.user_accounts,
            new_view.account_visibility,
            self.guild_config,
            emoji_map,
        )

        if deferred or interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=new_view)
        else:
            await interaction.response.edit_message(embed=embed, view=new_view)

    @discord.ui.button(row=0)
    async def toggle_global(self, interaction: discord.Interaction, button: discord.ui.Button):
        started = time.perf_counter()
        gw_ms = gateway_latency_ms(interaction)
        new_state = not self.is_tracked
        member_config, deferred = await run_with_defer_fallback(
            interaction,
            members.set_global_toggle(self.guild_id, self.user.id, new_state),
            thinking=False,
        )
        await self.refresh_view(interaction, member_config, deferred=deferred)
        log_interaction_timing("accounts:toggle_global", interaction, started, gw_ms, deferred=deferred)


class UserSettings(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="accounts", description="Open your personal accounts and tracking dashboard")
    @app_commands.guild_only()
    async def accounts_dashboard(self, interaction: discord.Interaction):
        started = time.perf_counter()
        gw_ms = gateway_latency_ms(interaction)
        if not interaction.guild:
            return await interaction.response.send_message("❌ This command can only be used inside a server.", ephemeral=True)

        async def _load_dashboard():
            return await asyncio.gather(
                users.get_user(
                    interaction.user.id,
                    projection={
                        "accounts.puuid": 1,
                        "accounts.display": 1,
                        "accounts.region": 1,
                        "accounts.game_name": 1,
                        "accounts.tag_line": 1,
                        "accounts.last_rank": 1,
                        "accounts.last_lp": 1,
                    },
                ),
                members.get_settings(interaction.guild_id, interaction.user.id),
                guilds.get_config(
                    interaction.guild_id,
                    projection={"dashboard_channel_id": 1, "announcement_channel_id": 1},
                ),
            )

        (user_doc, member_config, guild_config), deferred = await run_with_defer_fallback(
            interaction,
            _load_dashboard(),
            ephemeral=True,
        )
        user_accounts = user_doc.get("accounts", []) if user_doc else []
        emoji_map = getattr(self.bot, "app_emojis", {})

        embed = build_settings_embed(
            interaction.user,
            interaction.guild.name,
            member_config.get("enabled", True),
            user_accounts,
            member_config.get("account_visibility", {}),
            guild_config,
            emoji_map,
        )

        view = UserSettingsView(
            interaction.user,
            interaction.guild_id,
            interaction.guild.name,
            user_accounts,
            member_config,
            guild_config,
            interaction.client,
        )

        if deferred:
            await interaction.followup.send(embed=embed, view=view, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        log_interaction_timing("/accounts", interaction, started, gw_ms, deferred=deferred)


async def setup(bot):
    await bot.add_cog(UserSettings(bot))