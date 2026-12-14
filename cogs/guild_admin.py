import discord
from discord import app_commands
from discord.ext import commands
import logging
import time

from db import guilds
from config import QUEUE_ID_MAP
from utils.interactions import gateway_latency_ms, log_interaction_timing, run_with_defer_fallback

logger = logging.getLogger("GuildAdminCog")

def build_config_embed(guild: discord.Guild, config: dict) -> discord.Embed:
    """Builds the real-time config embed, including the server icon."""
    dash_ch = f"<#{config['dashboard_channel_id']}>" if config.get('dashboard_channel_id') else "Not Set"
    ann_ch = f"<#{config['announcement_channel_id']}>" if config.get('announcement_channel_id') else "Not Set"
    
    queues = config.get('announced_queue_ids', [])
    queues_str = ", ".join([f"{qid} ({QUEUE_ID_MAP.get(qid, 'Unknown')})" for qid in queues]) if queues else "None"

    embed = discord.Embed(title=f"⚙️ Configuration for {guild.name}", color=discord.Color.blurple())
    
    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)
        
    embed.add_field(
        name="Dashboard Channel", 
        value=f"{dash_ch}\n*⚠️ Make sure this is a dedicated channel where the dashboard is the ONLY message!*", 
        inline=False
    )
    embed.add_field(name="Match Results Channel", value=ann_ch, inline=False)

    embed.add_field(name="Tracked Queues", value=queues_str, inline=False)
    return embed


class QueueSelect(discord.ui.Select):
    """A multi-select dropdown restricted to competitive League Queues."""
    def __init__(self, current_queues: list[int]):
        options = [
            discord.SelectOption(label="Ranked Solo/Duo", value="420", description="Queue ID: 420", emoji="🏆"),
            discord.SelectOption(label="Ranked Flex", value="440", description="Queue ID: 440", emoji="🤝"),
            discord.SelectOption(label="Clash", value="700", description="Queue ID: 700", emoji="🚩"),
        ]
        
        for opt in options:
            if int(opt.value) in current_queues:
                opt.default = True

        super().__init__(
            placeholder="Select Game Queues to Track...",
            min_values=0,
            max_values=len(options),
            options=options,
            row=2
        )

    async def callback(self, interaction: discord.Interaction):
        started = time.perf_counter()
        gw_ms = gateway_latency_ms(interaction)
        selected_ids = [int(v) for v in self.values]
        new_config, deferred = await run_with_defer_fallback(
            interaction,
            guilds.update_config(self.view.guild_id, {"announced_queue_ids": selected_ids}),
            thinking=False,
        )
        await self.view.refresh_view(interaction, new_config, deferred=deferred)
        log_interaction_timing("admin:queue_select", interaction, started, gw_ms, deferred=deferred)


class AdminConfigView(discord.ui.View):
    """The main interactive control panel."""
    def __init__(self, guild_id: int, initial_config: dict):
        super().__init__(timeout=900)
        self.guild_id = guild_id
        self.config = initial_config
        
        current_queues = initial_config.get('announced_queue_ids', [])
        self.add_item(QueueSelect(current_queues))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.guild_id != self.guild_id
            or not isinstance(interaction.user, discord.Member)
            or not interaction.user.guild_permissions.manage_guild
        ):
            await interaction.response.send_message(
                "❌ You need the **Manage Server** permission in this server to change these settings.",
                ephemeral=True,
            )
            return False
        return True

    async def refresh_view(
        self,
        interaction: discord.Interaction,
        new_config: dict,
        *,
        deferred: bool = False,
    ):
        self.stop()
        embed = build_config_embed(interaction.guild, new_config)
        new_view = AdminConfigView(self.guild_id, new_config)

        if deferred or interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=new_view)
        else:
            await interaction.response.edit_message(embed=embed, view=new_view)

    @discord.ui.select(cls=discord.ui.ChannelSelect, placeholder="Select Dashboard Channel...", channel_types=[discord.ChannelType.text], row=0)
    async def select_dash(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        started = time.perf_counter()
        gw_ms = gateway_latency_ms(interaction)
        new_config, deferred = await run_with_defer_fallback(
            interaction,
            guilds.update_config(
                self.guild_id,
                {"dashboard_channel_id": select.values[0].id, "dashboard_message_id": None},
            ),
            thinking=False,
        )
        await self.refresh_view(interaction, new_config, deferred=deferred)
        log_interaction_timing("admin:select_dash", interaction, started, gw_ms, deferred=deferred)

    @discord.ui.select(cls=discord.ui.ChannelSelect, placeholder="Select Match Results Channel...", channel_types=[discord.ChannelType.text], row=1)
    async def select_ann(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        started = time.perf_counter()
        gw_ms = gateway_latency_ms(interaction)
        new_config, deferred = await run_with_defer_fallback(
            interaction,
            guilds.update_config(self.guild_id, {"announcement_channel_id": select.values[0].id}),
            thinking=False,
        )
        await self.refresh_view(interaction, new_config, deferred=deferred)
        log_interaction_timing("admin:select_ann", interaction, started, gw_ms, deferred=deferred)


class OnboardingView(discord.ui.View):
    """Initial view shown if the guild has no channels configured yet."""
    def __init__(self, guild_id: int, initial_config: dict):
        super().__init__(timeout=900)
        self.guild_id = guild_id
        self.config = initial_config
        self._creating = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if (
            interaction.guild_id != self.guild_id
            or not isinstance(interaction.user, discord.Member)
            or not interaction.user.guild_permissions.manage_guild
        ):
            await interaction.response.send_message(
                "❌ You need the **Manage Server** permission in this server to configure the bot.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(label="Create Channels For Me", style=discord.ButtonStyle.success, emoji="✨")
    async def btn_create(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self._creating:
            return await interaction.response.defer()
        self._creating = True
        self.stop()
        await interaction.response.defer()
        guild = interaction.guild

        # Permissions: Everyone can view but not send. Bot can do both.
        dashboard_overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=True, read_message_history=True, send_messages=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True)
        }

        dash_ch = None
        ann_ch = None
        saved = False
        try:
            # Attempt to create the channels
            dash_ch = await guild.create_text_channel('league-dashboard', overwrites=dashboard_overwrites, topic="Live tracked League of Legends matches.")
            ann_ch = await guild.create_text_channel('league-matches', topic="Post-game match results and scoreboards.")

            # Update DB with new channel IDs
            new_config = await guilds.update_config(self.guild_id, {
                "dashboard_channel_id": dash_ch.id,
                "dashboard_message_id": None,
                "announcement_channel_id": ann_ch.id
            })
            saved = True

            embed = build_config_embed(guild, new_config)
            view = AdminConfigView(self.guild_id, new_config)
            await interaction.edit_original_response(content="✅ **Setup Complete! Channels created.**", embed=embed, view=view)

        except discord.Forbidden:
            if not saved:
                for ch in (ann_ch, dash_ch):
                    if ch is not None:
                        try:
                            await ch.delete(reason="FeedWatch setup rollback after partial channel creation")
                        except discord.HTTPException:
                            pass
            # FALLBACK: Bot lacks permissions. Drop them into the manual setup with a warning.
            fallback_config = await guilds.get_config(self.guild_id) if saved else self.config
            embed = build_config_embed(guild, fallback_config)
            view = AdminConfigView(self.guild_id, fallback_config)
            await interaction.edit_original_response(
                content="⚠️ **I don't have the `Manage Channels` or `Manage Roles` permissions needed to create channels.**\nNo worries, you can manually select existing channels below!\n\n*(🚨 **Important:** Ensure I have `Send Messages`, `View Channel`, and `Embed Links` permissions in the channels you choose!)*", 
                embed=embed, 
                view=view
            )
            
        except Exception as e:
            if not saved:
                for ch in (ann_ch, dash_ch):
                    if ch is not None:
                        try:
                            await ch.delete(reason="FeedWatch setup rollback after error")
                        except discord.HTTPException:
                            pass
            logger.error(f"Failed to create channels for guild {guild.id}: {e}")
            fallback_config = await guilds.get_config(self.guild_id) if saved else self.config
            embed = build_config_embed(guild, fallback_config)
            view = AdminConfigView(self.guild_id, fallback_config)
            await interaction.edit_original_response(
                content="❌ **An unexpected error occurred while creating channels.** Please select existing channels below instead.",
                embed=embed,
                view=view
            )

    @discord.ui.button(label="I'll Use Existing Channels", style=discord.ButtonStyle.secondary, emoji="🛠️")
    async def btn_manual(self, interaction: discord.Interaction, button: discord.ui.Button):
        started = time.perf_counter()
        gw_ms = gateway_latency_ms(interaction)
        self.stop()
        embed = build_config_embed(interaction.guild, self.config)
        view = AdminConfigView(self.guild_id, self.config)
        await interaction.response.edit_message(
            content="✅ **Manual Setup**\nPlease select your existing channels below.\n\n*(🚨 **Important:** Ensure the bot has `Send Messages`, `View Channel`, and `Embed Links` permissions in the selected channels!)*", 
            embed=embed, 
            view=view
        )
        log_interaction_timing("admin:btn_manual", interaction, started, gw_ms, deferred=False)


class GuildAdmin(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            msg = "❌ You need the **Manage Server** permission to use `/admin`."
        elif isinstance(error, app_commands.NoPrivateMessage):
            msg = "❌ This command can only be used inside a server."
        else:
            logger.exception(f"GuildAdmin command error: {error}")
            msg = "❌ Something went wrong while running `/admin`. Please try again."

        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name="admin", description="Open the FeedWatch Configuration Panel")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def admin_config(self, interaction: discord.Interaction):
        started = time.perf_counter()
        gw_ms = gateway_latency_ms(interaction)
        if not interaction.guild:
            return await interaction.response.send_message("❌ This command can only be used inside a server.", ephemeral=True)

        config, deferred = await run_with_defer_fallback(
            interaction,
            guilds.get_config(interaction.guild_id),
            ephemeral=True,
        )

        # Check if this is a first-time setup (no channels assigned)
        if not config.get('dashboard_channel_id') and not config.get('announcement_channel_id'):
            embed = discord.Embed(
                title="Welcome!",
                description="It looks like you haven't set up your channels yet.\n\n"
                            "I need a **Dashboard Channel** (for live game tracking) and a **Match Results Channel** (for post-game scoreboards).\n\n"
                            "Would you like me to automatically create and configure these channels for you, or do you want to assign existing ones?",
                color=discord.Color.brand_green()
            )
            view = OnboardingView(interaction.guild_id, config)
        else:
            # Drop straight into standard config panel
            embed = build_config_embed(interaction.guild, config)
            view = AdminConfigView(interaction.guild_id, config)

        if deferred:
            await interaction.followup.send(embed=embed, view=view, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        log_interaction_timing("/admin", interaction, started, gw_ms, deferred=deferred)


async def setup(bot):
    await bot.add_cog(GuildAdmin(bot))