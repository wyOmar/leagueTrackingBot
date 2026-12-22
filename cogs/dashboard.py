import discord
from discord.ext import commands, tasks
import asyncio
import logging
from datetime import datetime, timezone
import json
from pathlib import Path
import urllib.parse

from db.guilds import update_config, get_announced_queue_union
from db import members as db_members
from utils.riot_client import riot_client, StreamerModeException
from db.mongo import users_collection, guilds_collection
from config import QUEUE_ID_MAP, PLATFORM_MAP
from utils.helpers import get_rank_value, format_rank_string
from utils.image_generator import reload_champion_index
from scripts.update_assets import update_champions

logger = logging.getLogger("DashboardCog")

REVERSE_PLATFORM_MAP = {v: k for k, v in PLATFORM_MAP.items()}
CHAMPION_JSON_PATH = Path(__file__).resolve().parent.parent / "champion.json"


class Dashboard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.active_games = {} 
        self.streamer_mode_games = {} 
        self.champion_data = self.load_champion_data()
        
        self.spectator_poll.start()
        self.refresh_champions.start()

    def cog_unload(self):
        self.spectator_poll.cancel()
        self.refresh_champions.cancel()

    @tasks.loop(hours=24)
    async def refresh_champions(self):
        """Fetch names and icons of champions released since the image was built."""
        try:
            await update_champions()
        except Exception as e:
            logger.warning(f"Could not refresh champion data; will retry tomorrow: {e}")
        self.champion_data = self.load_champion_data() or self.champion_data
        reload_champion_index()

    def load_champion_data(self):
        try:
            with open(CHAMPION_JSON_PATH, "r", encoding="utf-8") as f:
                champ_data = json.load(f)
            return {
                int(v["key"]): {"name": v["name"], "id": v["id"]} 
                for v in champ_data["data"].values()
            }
        except Exception as e:
            logger.warning(f"Could not load champion.json. Error: {e}")
            return {}

    def _build_active_data(self, puuid: str, info: dict, game_data: dict, participant: dict) -> dict:
        """Build active-game payload for a tracked participant and dispatch name changes."""
        riot_id_str = participant.get("riotId")
        new_game_name = None
        new_tag_line = None

        if riot_id_str and "#" in riot_id_str:
            new_game_name, new_tag_line = riot_id_str.split("#", 1)
        else:
            new_game_name = participant.get("riotIdGameName")
            new_tag_line = participant.get("riotIdTagline")

        if new_game_name and new_tag_line:
            new_display = f"{new_game_name}#{new_tag_line}"
            old_display = info.get("display")
            if old_display and old_display not in ("Unknown#", "Unknown#0000") and old_display != new_display:
                self.bot.dispatch(
                    "league_name_change",
                    info["discord_id"],
                    puuid,
                    old_display,
                    new_game_name,
                    new_tag_line,
                    new_display,
                )
            info["display"] = new_display

        champ_info = self.champion_data.get(participant["championId"], {"name": "Unknown", "id": "Unknown"})
        platform_id = (game_data.get("platformId") or info["platform"]).lower()

        return {
            "discord_id": info["discord_id"],
            "display": info["display"] or "Unknown#0000",
            "last_rank": info["last_rank"],
            "last_lp": info["last_lp"],
            "game_id": game_data["gameId"],
            "champion_name": champ_info["name"],
            "champion_id": champ_info["id"],
            "platform": platform_id,
            "queue_id": game_data.get("gameQueueConfigId") or 0,
            "start_time": game_data.get("gameStartTime", 0),
        }

    async def check_single_account(self, puuid: str, info: dict) -> tuple[str, str, dict, dict | None]:
        """Worker function to check a single account concurrently."""
        platform = info["platform"]
        try:
            game_data = await riot_client.check_active_game(platform, puuid, detect_streamer=True)
            if game_data is None:
                return "none", puuid, {}, None

            participant = next((p for p in game_data.get("participants", []) if p.get("puuid") == puuid), None)
            if not participant:
                return "none", puuid, {}, None

            active_data = self._build_active_data(puuid, info, game_data, participant)
            return "active", puuid, active_data, game_data
        except StreamerModeException:
            streamer_data = {
                "discord_id": info["discord_id"],
                "display": info["display"] or "Unknown#0000",
                "platform": platform,
                "start_time": int(datetime.now(timezone.utc).timestamp() * 1000)
            }
            return "streamer", puuid, streamer_data, None
        except Exception as e:
            logger.error(f"Failed to check active game for {puuid}: {e}")
            return "error", puuid, {}, None

    @tasks.loop(minutes=2)
    async def spectator_poll(self):
        try:
            logger.info("Running scalable spectator heartbeat...")

            all_users, announced_queues = await asyncio.gather(
                users_collection.find(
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
                ).to_list(length=None),
                get_announced_queue_union(),
            )

            all_accounts = {}
            for user in all_users:
                discord_id = user["_id"]
                for acc in user.get("accounts", []):
                    puuid = acc.get("puuid")
                    platform = acc.get("platform")
                    if puuid and platform:
                        display = acc.get("display") or (
                            f"{acc.get('game_name')}#{acc.get('tag_line')}"
                            if acc.get("game_name") and acc.get("tag_line")
                            else "Unknown#0000"
                        )
                        all_accounts[puuid] = {
                            "discord_id": discord_id,
                            "platform": platform,
                            "display": display,
                            "last_rank": acc.get("last_rank") or "Unranked",
                            "last_lp": int(acc.get("last_lp") or 0)
                        }

            new_active_games = {}
            new_streamer_mode_games = {}
            checked_puuids: set[str] = set()
            had_errors = False
            matches_cog = self.bot.get_cog("Matches")

            def _record_result(status: str, puuid: str, data: dict, raw_game: dict | None):
                nonlocal had_errors
                if status == "active":
                    new_active_games[puuid] = data
                    if matches_cog:
                        matches_cog.add_active_game(puuid, data, allowed_queues=announced_queues)
                    # Short-circuit any tracked teammates present in the same Spectator response
                    if raw_game:
                        for p in raw_game.get("participants", []):
                            teammate_puuid = p.get("puuid")
                            if (
                                teammate_puuid
                                and teammate_puuid != puuid
                                and teammate_puuid in all_accounts
                                and teammate_puuid not in new_active_games
                            ):
                                teammate_data = self._build_active_data(
                                    teammate_puuid, all_accounts[teammate_puuid], raw_game, p
                                )
                                new_active_games[teammate_puuid] = teammate_data
                                checked_puuids.add(teammate_puuid)
                                if matches_cog:
                                    matches_cog.add_active_game(
                                        teammate_puuid, teammate_data, allowed_queues=announced_queues
                                    )
                elif status == "streamer":
                    existing = self.streamer_mode_games.get(puuid)
                    if existing:
                        data["start_time"] = existing["start_time"]
                    new_streamer_mode_games[puuid] = data
                elif status == "error":
                    had_errors = True

            # Phase 1: check one representative per previously-active game_id to deduplicate premades
            prev_by_game: dict[tuple[str, int], list[str]] = {}
            for prev_puuid, prev_data in self.active_games.items():
                if prev_puuid in all_accounts:
                    key = (prev_data["platform"], prev_data["game_id"])
                    prev_by_game.setdefault(key, []).append(prev_puuid)

            phase1_reps = [puuids[0] for puuids in prev_by_game.values() if puuids]
            if phase1_reps:
                checked_puuids.update(phase1_reps)
                phase1_results = await asyncio.gather(
                    *(self.check_single_account(p, all_accounts[p]) for p in phase1_reps)
                )
                for res in phase1_results:
                    _record_result(*res)

            # Phase 2: check remaining accounts concurrently (bounded by RiotClient's per-host & global semaphores)
            remaining = [p for p in all_accounts if p not in checked_puuids]
            if remaining:
                phase2_results = await asyncio.gather(
                    *(self.check_single_account(p, all_accounts[p]) for p in remaining)
                )
                for res in phase2_results:
                    _record_result(*res)

            self.active_games = new_active_games
            self.streamer_mode_games = new_streamer_mode_games

            if matches_cog:
                live_match_keys = {
                    f"{g['platform'].upper()}_{g['game_id']}"
                    for g in new_active_games.values()
                    if g.get("platform") and g.get("game_id")
                }
                matches_cog.sync_live_games(live_match_keys, had_errors=had_errors)

            await self.update_all_dashboards()
        except Exception:
            logger.exception("Unhandled error in spectator_poll; will retry next cycle.")

    async def update_all_dashboards(self):
        guild_configs = await guilds_collection.find(
            {"dashboard_channel_id": {"$ne": None}},
            {"dashboard_channel_id": 1, "dashboard_message_id": 1},
        ).to_list(length=None)
        if not guild_configs:
            return

        # Pre-resolve channels and collect all (guild_id, discord_id) pairs for one batched member lookup
        guild_entries = []
        member_doc_ids: list[str] = []
        for guild_config in guild_configs:
            guild_id = int(guild_config["_id"])
            channel = self.bot.get_channel(guild_config["dashboard_channel_id"])
            if not channel:
                continue
            guild_entries.append((guild_id, channel, guild_config.get("dashboard_message_id")))
            for game in self.active_games.values():
                if channel.guild.get_member(int(game["discord_id"])):
                    member_doc_ids.append(f"{guild_id}_{game['discord_id']}")
            for streamer in self.streamer_mode_games.values():
                if channel.guild.get_member(int(streamer["discord_id"])):
                    member_doc_ids.append(f"{guild_id}_{streamer['discord_id']}")

        member_settings_map = await db_members.get_settings_bulk(member_doc_ids)

        async def _update_one(guild_id: int, channel, dashboard_message_id):
            try:
                visible_games = []
                visible_streamers = []

                for puuid, game in self.active_games.items():
                    if not channel.guild.get_member(int(game["discord_id"])):
                        continue
                    member_setting = member_settings_map.get(f"{guild_id}_{game['discord_id']}")
                    if not member_setting or (
                        member_setting.get("enabled", True)
                        and (member_setting.get("account_visibility") or {}).get(puuid, True)
                    ):
                        visible_games.append(game)

                for puuid, streamer in self.streamer_mode_games.items():
                    if not channel.guild.get_member(int(streamer["discord_id"])):
                        continue
                    member_setting = member_settings_map.get(f"{guild_id}_{streamer['discord_id']}")
                    if not member_setting or (
                        member_setting.get("enabled", True)
                        and (member_setting.get("account_visibility") or {}).get(puuid, True)
                    ):
                        visible_streamers.append(streamer)

                await self.send_or_update_dashboard(guild_id, channel, dashboard_message_id, visible_games, visible_streamers)
            except Exception:
                logger.exception(f"Failed updating dashboard for guild {guild_id}")

        await asyncio.gather(*(_update_one(gid, ch, mid) for gid, ch, mid in guild_entries))

    async def send_or_update_dashboard(self, guild_id, channel, dashboard_message_id, games, streamers):
        emoji_map = getattr(self.bot, "app_emojis", {})
        
        marker = "**Active Games**"
        now_unix = int(datetime.now(timezone.utc).timestamp())
        footer = f"\n\n**Last Updated:** <t:{now_unix}:R>"
        
        MAX_DESC_LENGTH = 3900 
        
        if not games and not streamers:
            description = f"_No tracked accounts are currently in a game._{footer}"
        else:
            reverse_platform_map = REVERSE_PLATFORM_MAP
            
            grouped_games_dict = {}
            for g in games:
                grouped_games_dict.setdefault(g["game_id"], []).append(g)
                
            def get_queue_priority(players):
                qid = players[0].get("queue_id")
                if qid == 420: return 1
                if qid == 440: return 2
                if qid in (400, 430, 480, 490): return 3
                if qid == 450: return 4
                return 5
                
            sorted_games = sorted(grouped_games_dict.values(), key=get_queue_priority)
            
            current_desc = ""
            omitted_count = 0
            
            for players in sorted_games:
                queue_id = players[0]["queue_id"]
                start_ms = players[0]["start_time"]
                queue_str = QUEUE_ID_MAP.get(queue_id, f"Queue {queue_id}")
                
                if queue_id == 420:
                    best_rank, best_val, best_lp = "Unranked", -1, 0
                    for p in players:
                        val = get_rank_value(p["last_rank"], p["last_lp"])
                        if val > best_val:
                            best_val, best_rank, best_lp = val, p["last_rank"], p["last_lp"]
                            
                    if best_rank != "Unranked":
                        formatted_rank = format_rank_string(best_rank, best_lp, emoji_map, include_lp_for_non_apex=False)
                        header = f"**{queue_str} — {formatted_rank}**"
                    else:
                        header = f"**{queue_str} — Unranked**"
                else:
                    header = f"**{queue_str}**"
                
                player_lines = []
                for p in players:
                    champ_id = p.get('champion_id', 'Unknown')
                    champ_emoji = emoji_map.get(champ_id, p['champion_name'])
                    
                    poro_region = reverse_platform_map.get(p['platform'], p['platform'])
                    disp = p.get('display') or 'Unknown#0000'
                    encoded_id = urllib.parse.quote(disp.replace('#', '-'), safe='')
                    poro_url = f"https://porofessor.gg/live/{poro_region}/{encoded_id}"
                    player_lines.append(f"<@{p['discord_id']}> ([{disp}]({poro_url})) — {champ_emoji}")
                    
                time_str = f"Started <t:{int(start_ms // 1000)}:R>" if start_ms else "Start time unknown"
                
                block = f"\n{header}\n" + "\n".join(player_lines) + f"\n{time_str}\n"
                
                if len(current_desc) + len(block) > MAX_DESC_LENGTH:
                    omitted_count += len(players)
                else:
                    current_desc += block

            for s in streamers:
                start_ms = s["start_time"]
                time_str = f"Started <t:{int(start_ms // 1000)}:R>" if start_ms else "Start time unknown"
                poro_region = reverse_platform_map.get(s['platform'], s['platform'])
                disp = s.get('display') or 'Unknown#0000'
                encoded_id = urllib.parse.quote(disp.replace('#', '-'), safe='')
                poro_url = f"https://porofessor.gg/live/{poro_region}/{encoded_id}"
                
                block = f"\n**Streamer Mode (Hidden Game)**\n<@{s['discord_id']}> ([{disp}]({poro_url}))\n{time_str}\n"
                
                if len(current_desc) + len(block) > MAX_DESC_LENGTH:
                    omitted_count += 1
                else:
                    current_desc += block
                    
            if omitted_count > 0:
                current_desc += f"\n*...and {omitted_count} more tracked player(s) currently in-game.*"
                
            description = current_desc + footer

        embed = discord.Embed(
            title="Dashboard",
            description=description,
            color=discord.Color.blue()
        )

        if dashboard_message_id:
            try:
                partial_msg = channel.get_partial_message(dashboard_message_id)
                await partial_msg.edit(content=marker, embed=embed)
                return  
            except discord.NotFound:
                logger.info(f"Dashboard message {dashboard_message_id} not found in {channel.id}. Sending new one.")
            except discord.Forbidden:
                logger.warning(f"Bot lacks permissions to edit the dashboard in channel {channel.id}.")
                return
            except discord.HTTPException as e:
                logger.error(f"HTTP error editing dashboard in channel {channel.id}: {e}")
                return

        try:
            new_msg = await channel.send(content=marker, embed=embed)
            await update_config(guild_id, {"dashboard_message_id": new_msg.id})
        except discord.Forbidden:
            logger.warning(f"Bot lacks permissions to send the dashboard in channel {channel.id}.")
        except Exception as e:
            logger.error(f"Failed to send new dashboard in channel {channel.id}: {e}")

    @spectator_poll.before_loop
    async def before_spectator_poll(self):
        await self.bot.wait_until_ready()

async def setup(bot):
    await bot.add_cog(Dashboard(bot))