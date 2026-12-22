import discord
from discord.ext import commands, tasks
import asyncio
import aiohttp
from collections import OrderedDict
import io
import logging
import time
from datetime import datetime, timezone
from urllib.parse import quote

from utils.riot_client import riot_client
from db.mongo import users_collection, guilds_collection
from db import active_games as db_active_games
from db import matches as db_matches
from db import members as db_members
from db import users
from config import QUEUE_ID_MAP, PLATFORM_MAP, QUEUE_SOLO

from utils.image_generator import make_grouped_champion_images
from utils.helpers import (
    compute_rank_change,
    format_lp_delta,
    format_rank_label,
    format_rank_string,
)

logger = logging.getLogger("MatchesCog")

ACTIVE_GAME_TTL_SECONDS = 3 * 60 * 60  # Evict stale active_games entries after 3 hours
DISAPPEARED_GRACE_SECONDS = 12 * 60    # Evict cancelled/custom games 12m after disappearing from Spectator
MAX_ANNOUNCED_CACHE = 2000
MIN_STREAK_DISPLAY = 3
# Seconds between attempts, on top of discord.py's own quick retries
ANNOUNCE_RETRY_DELAYS = (10, 30, 120)
# Outages worth retrying. Others, such as missing permissions, would only fail again.
TRANSIENT_SEND_ERRORS = (discord.DiscordServerError, aiohttp.ClientError, asyncio.TimeoutError, OSError)

REVERSE_PLATFORM_MAP = {v: k for k, v in PLATFORM_MAP.items()}
ROLE_EMOJI_MAP = {
    "TOP": "Top_icon",
    "JUNGLE": "Jungle_icon",
    "MIDDLE": "Middle_icon",
    "BOTTOM": "Bottom_icon",
    "UTILITY": "Support_icon",
}
ROLE_LOG_MAP = {
    (100, "TOP"): 1, (100, "JUNGLE"): 2, (100, "MIDDLE"): 3, (100, "BOTTOM"): 4, (100, "UTILITY"): 5,
    (200, "TOP"): 6, (200, "JUNGLE"): 7, (200, "MIDDLE"): 8, (200, "BOTTOM"): 9, (200, "UTILITY"): 10,
}


def parse_mongo_number(val) -> int:
    """Helper to safely parse numbers that might be in MongoDB Extended JSON format."""
    if val is None:
        return 0
    if isinstance(val, dict):
        return int(val.get("$numberLong", val.get("$numberInt", 0)))
    return int(val)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def format_names(names: list[str]) -> str:
    """Formats a list of names with proper English commas and 'and'."""
    if len(names) == 1:
        return names[0]
    elif len(names) == 2:
        return f"{names[0]} and {names[1]}"
    else:
        return ", ".join(names[:-1]) + f", and {names[-1]}"


class Matches(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.active_games = {}
        self.announced_matches: OrderedDict[str, None] = OrderedDict()

        self.match_history_poll.start()

    def cog_unload(self):
        self.match_history_poll.cancel()

    def _mark_announced(self, match_id: str):
        key = match_id.upper()
        self.announced_matches[key] = None
        self.announced_matches.move_to_end(key)
        while len(self.announced_matches) > MAX_ANNOUNCED_CACHE:
            self.announced_matches.popitem(last=False)

    def add_active_game(self, puuid: str, game_data: dict, allowed_queues: set[int] | None = None):
        game_id = game_data.get("game_id")
        platform = game_data.get("platform")
        queue_id = game_data.get("queue_id", 0)
        if not game_id or not platform:
            return
        if allowed_queues is not None and queue_id not in allowed_queues:
            return

        match_key = f"{platform.upper()}_{game_id}"
        if match_key in self.announced_matches:
            return

        existing = self.active_games.get(match_key)
        if existing:
            if puuid not in existing["puuids"]:
                existing["puuids"].append(puuid)
            existing["disappeared_at"] = None
        else:
            self.active_games[match_key] = {
                "game_id": game_id,
                "platform": platform,
                "queue_id": queue_id,
                "puuids": [puuid],
                "added_at": time.monotonic(),
                "disappeared_at": None,
            }

    def sync_live_games(self, live_match_keys: set[str], *, had_errors: bool = False):
        """Mark games that disappeared from Spectator so cancelled/custom games evict after grace period."""
        now = time.monotonic()
        for match_key, info in self.active_games.items():
            if match_key in live_match_keys:
                info["disappeared_at"] = None
            elif not had_errors and info.get("disappeared_at") is None:
                info["disappeared_at"] = now

    async def _persist_new_games(self):
        new_games = {k: v for k, v in self.active_games.items() if not v.get("persisted")}
        if not new_games:
            return
        try:
            await db_active_games.save_active_games(new_games)
            for info in new_games.values():
                info["persisted"] = True
        except Exception as e:
            logger.warning(f"Failed to persist active games; will retry next poll: {e}")

    async def _restore_active_games(self):
        """Reload games tracked before a restart. Ones that already ended are announced on the next poll."""
        try:
            docs = await db_active_games.load_active_games()
        except Exception as e:
            logger.error(f"Failed to restore active games: {e}")
            return
        now = datetime.now(timezone.utc)
        for doc in docs:
            age = (now - doc["added_at"].replace(tzinfo=timezone.utc)).total_seconds()
            self.active_games.setdefault(doc["_id"], {
                "game_id": doc["game_id"],
                "platform": doc["platform"],
                "queue_id": doc["queue_id"],
                "puuids": doc["puuids"],
                "added_at": time.monotonic() - age,
                "disappeared_at": None,
                "persisted": True,
            })
        if docs:
            logger.info(f"Restored {len(docs)} active game(s) from before restart.")

    @tasks.loop(seconds=45)
    async def match_history_poll(self):
        await self._persist_new_games()
        now = time.monotonic()
        to_remove_keys: list[str] = []
        to_poll: list[tuple[str, dict]] = []

        for match_key, info in list(self.active_games.items()):
            game_id = info.get("game_id")
            platform = info.get("platform")
            puuids = info.get("puuids") or []
            if not game_id or not platform or not puuids:
                to_remove_keys.append(match_key)
                continue

            if now - info.get("added_at", now) > ACTIVE_GAME_TTL_SECONDS:
                logger.info(f"Evicting stale active game {match_key} after TTL.")
                to_remove_keys.append(match_key)
                continue

            disappeared_at = info.get("disappeared_at")
            if disappeared_at is not None and (now - disappeared_at) > DISAPPEARED_GRACE_SECONDS:
                logger.info(f"Evicting missing/cancelled game {match_key} after grace period.")
                to_remove_keys.append(match_key)
                continue

            if match_key in self.announced_matches:
                to_remove_keys.append(match_key)
                continue

            to_poll.append((match_key, info))

        async def _poll_one(match_key: str, info: dict):
            platform = info["platform"]
            rep_puuid = info["puuids"][0]
            try:
                recent_matches = await riot_client.get_recent_matches(platform, rep_puuid, count=3)
                matched_id = next(
                    (mid for mid in recent_matches if mid.upper() == match_key),
                    None,
                )
                if not matched_id:
                    return

                if matched_id.upper() in self.announced_matches:
                    to_remove_keys.append(match_key)
                    return

                match_data = await riot_client.get_match(platform, matched_id)

                game_info = match_data.get("info", {})
                game_duration = parse_mongo_number(game_info.get("gameDuration", 0))
                participants = game_info.get("participants", [])
                early_surrender = bool(participants and participants[0].get("gameEndedInEarlySurrender"))
                if game_duration < 210 or early_surrender:
                    logger.info(f"Match {matched_id} was a remake. Skipping announcement.")
                    self._mark_announced(matched_id)
                    to_remove_keys.append(match_key)
                    return

                await self.process_and_announce_match(matched_id, match_data)
                to_remove_keys.append(match_key)

            except Exception as e:
                logger.error(f"Error polling match history for {match_key} ({rep_puuid}): {e}")

        if to_poll:
            await asyncio.gather(*(_poll_one(mk, info) for mk, info in to_poll))

        for match_key in to_remove_keys:
            self.active_games.pop(match_key, None)
        if to_remove_keys:
            try:
                await db_active_games.delete_active_games(to_remove_keys)
            except Exception as e:
                logger.warning(f"Failed to delete finished games: {e}")

    async def process_and_announce_match(self, match_id: str, match_data: dict):
        queue_id = match_data["info"]["queueId"]
        participants = match_data["info"]["participants"]
        participant_puuids = [p["puuid"] for p in participants if p.get("puuid")]

        matched_users = await users_collection.find(
            {"accounts.puuid": {"$in": participant_puuids}}
        ).to_list(length=None)

        puuid_to_owner: dict[str, tuple[str, dict]] = {}
        user_all_puuids: dict[str, list[str]] = {}
        for user in matched_users:
            uid = str(user["_id"])
            all_puuids: list[str] = []
            for acc in user.get("accounts", []):
                acc_puuid = acc.get("puuid")
                if acc_puuid:
                    puuid_to_owner[acc_puuid] = (user["_id"], dict(acc))
                    all_puuids.append(acc_puuid)
            user_all_puuids[uid] = all_puuids

        tracked_participants = []
        tracked_puuids = []
        for p in participants:
            puuid = p.get("puuid")
            if puuid in puuid_to_owner:
                discord_id, account_info = puuid_to_owner[puuid]
                tracked_puuids.append(puuid)
                tracked_participants.append({
                    "discord_id": discord_id,
                    "puuid": puuid,
                    "account_info": account_info,
                    "stats": p
                })

        if not tracked_participants:
            self._mark_announced(match_id)
            return

        if not await db_matches.save_match(match_data, tracked_puuids):
            self._mark_announced(match_id)
            logger.info(f"Match {match_id} already announced. Skipping duplicate announcement.")
            return

        # Check for Riot ID name changes for all tracked participants
        for tp in tracked_participants:
            acc_info = tp["account_info"]
            stats = tp["stats"]

            new_game_name = stats.get("riotIdGameName")
            new_tag_line = stats.get("riotIdTagline")
            if not (new_game_name and new_tag_line):
                riot_id_str = stats.get("riotId")
                if riot_id_str and "#" in riot_id_str:
                    new_game_name, new_tag_line = riot_id_str.split("#", 1)

            if new_game_name and new_tag_line:
                new_display = f"{new_game_name}#{new_tag_line}"
                old_display = acc_info.get("display") or (
                    f"{acc_info.get('game_name')}#{acc_info.get('tag_line')}"
                    if acc_info.get("game_name") and acc_info.get("tag_line")
                    else None
                )
                if old_display and old_display not in ("Unknown#", "Unknown#0000") and old_display != new_display:
                    self.bot.dispatch(
                        "league_name_change",
                        tp["discord_id"],
                        tp["puuid"],
                        old_display,
                        new_game_name,
                        new_tag_line,
                        new_display,
                    )
                acc_info["game_name"] = new_game_name
                acc_info["tag_line"] = new_tag_line
                acc_info["display"] = new_display

        # Only Ranked Solo/Duo (420) updates RANKED_SOLO_5x5 rank and Solo/Duo streaks; fetch concurrently alongside guild configs
        current_end_ts = parse_mongo_number(match_data["info"].get("gameEndTimestamp", 0))

        async def _fetch_rank_for(tp: dict):
            platform = tp["account_info"].get("platform")
            if queue_id != QUEUE_SOLO or not platform:
                return None
            return await riot_client.get_rank(platform, tp["puuid"])

        async def _fetch_streak_for(tp: dict):
            if queue_id != QUEUE_SOLO:
                return None
            puuids = user_all_puuids.get(str(tp["discord_id"])) or [tp["puuid"]]
            try:
                return await db_matches.get_solo_streak(
                    puuids,
                    match_id,
                    bool(tp["stats"].get("win")),
                    current_end_ts=current_end_ts or None,
                )
            except Exception as e:
                logger.warning(f"Failed to compute Solo/Duo streak for {tp['discord_id']}: {e}")
                return None

        guild_configs_task = guilds_collection.find(
            {"announcement_channel_id": {"$ne": None}, "announced_queue_ids": queue_id},
            {"announcement_channel_id": 1},
        ).to_list(length=None)

        rank_results, streak_results, guild_configs = await asyncio.gather(
            asyncio.gather(*(_fetch_rank_for(tp) for tp in tracked_participants)),
            asyncio.gather(*(_fetch_streak_for(tp) for tp in tracked_participants)),
            guild_configs_task,
        )

        rank_updates: list[tuple[str | int, str, str, int]] = []
        for tp, rank_result, streak_count in zip(tracked_participants, rank_results, streak_results):
            acc_info = tp["account_info"]
            old_rank = acc_info.get("last_rank", "Unranked")
            old_lp = int(acc_info.get("last_lp") or 0)
            win = bool(tp["stats"].get("win"))
            if rank_result is not None:
                rank_str, lp = rank_result
                tp["rank"] = (rank_str, lp)
                lp_delta, direction = compute_rank_change(old_rank, old_lp, rank_str, lp)
                if direction == "promoted" and not win:
                    direction = None
                elif direction == "demoted" and win:
                    direction = None
                tp["lp_delta"] = lp_delta
                tp["rank_change"] = direction
                if rank_str != old_rank or lp != old_lp:
                    rank_updates.append((tp["discord_id"], tp["puuid"], rank_str, lp))
            else:
                tp["rank"] = (old_rank, old_lp)
                tp["lp_delta"] = None
                tp["rank_change"] = None

            tp["streak"] = streak_count if (streak_count is not None and streak_count >= MIN_STREAK_DISPLAY) else None

        await self._announce_to_guilds(match_id, match_data, tracked_participants, guild_configs)

        # Anything raising above is retried on the next poll. From here the messages are out, so never
        # retry. Ranks are saved last because a retry needs the old ones to compute the LP change.
        self._mark_announced(match_id)
        try:
            await db_matches.mark_match_announced(match_id)
            if rank_updates:
                await users.bulk_update_account_ranks(rank_updates)
        except Exception as e:
            logger.error(f"Failed to finalize announced match {match_id}: {e}")

    async def _announce_to_guilds(
        self,
        match_id: str,
        match_data: dict,
        tracked_participants: list[dict],
        guild_configs: list[dict],
    ):
        if not guild_configs:
            return

        # Pre-resolve channels and batch all per-guild member visibility checks in 1 DB round-trip
        candidate_guilds = []
        member_doc_ids: list[str] = []
        for guild_config in guild_configs:
            guild_id = int(guild_config["_id"])
            channel = self.bot.get_channel(guild_config["announcement_channel_id"])
            if not channel:
                continue
            present_tps = [tp for tp in tracked_participants if channel.guild.get_member(int(tp["discord_id"]))]
            if not present_tps:
                continue
            candidate_guilds.append((guild_id, channel, present_tps))
            for tp in present_tps:
                member_doc_ids.append(f"{guild_id}_{tp['discord_id']}")

        if not candidate_guilds:
            return

        member_settings_map = await db_members.get_settings_bulk(member_doc_ids)

        def _visible_in_guild(guild_id: int, tps: list[dict], settings_map: dict[str, dict]) -> list[dict]:
            visible = []
            for tp in tps:
                member_setting = settings_map.get(f"{guild_id}_{tp['discord_id']}")
                if member_setting:
                    if not member_setting.get("enabled", True):
                        continue
                    if not (member_setting.get("account_visibility") or {}).get(tp["puuid"], True):
                        continue
                visible.append(tp)
            return visible

        async def _reload_visible(guild_id: int, tps: list[dict]) -> list[dict]:
            """Respect accounts hidden, removed or claimed by someone else while a retry was waiting."""
            links = await users.get_account_links([tp["puuid"] for tp in tps])
            tps = [tp for tp in tps if (str(tp["discord_id"]), tp["puuid"]) in links]
            settings_map = await db_members.get_settings_bulk([f"{guild_id}_{tp['discord_id']}" for tp in tps])
            return _visible_in_guild(guild_id, tps, settings_map)

        # Memoize rendered PNG bytes per unique visible (champion, role) tuple to avoid duplicate PIL work
        # while preserving per-guild visibility/privacy.
        image_cache: dict[tuple[tuple[str, str], ...], bytes] = {}
        image_locks: dict[tuple[tuple[str, str], ...], asyncio.Lock] = {}

        async def _get_cached_image(image_data: list[tuple[str, str]]) -> io.BytesIO:
            key = tuple(image_data)
            cached = image_cache.get(key)
            if cached is not None:
                return io.BytesIO(cached)
            lock = image_locks.setdefault(key, asyncio.Lock())
            async with lock:
                cached = image_cache.get(key)
                if cached is None:
                    buf = await asyncio.to_thread(make_grouped_champion_images, list(key))
                    cached = buf.getvalue()
                    image_cache[key] = cached
                return io.BytesIO(cached)

        async def _send_to_guild(channel: discord.TextChannel, visible_participants: list[dict]):
            if visible_participants:
                teams = {}
                for tp in visible_participants:
                    team_id = tp["stats"].get("teamId")
                    teams.setdefault(team_id, []).append(tp)

                if len(teams) == 1:
                    team_players = list(teams.values())[0]
                    if len(team_players) == 1:
                        await self.send_solo_announcement(
                            channel, match_id, match_data, team_players[0], _get_cached_image
                        )
                    else:
                        await self.send_grouped_announcement(
                            channel, match_id, match_data, team_players, _get_cached_image
                        )
                elif len(teams) == 2:
                    team_a, team_b = list(teams.values())
                    await self.send_showdown_announcement(
                        channel, match_id, match_data, team_a, team_b, _get_cached_image
                    )
                else:
                    await self.send_grouped_announcement(
                        channel, match_id, match_data, visible_participants, _get_cached_image
                    )

        async def _announce_in_guild(guild_id: int, channel: discord.TextChannel, present_tps: list[dict]):
            visible_tps = _visible_in_guild(guild_id, present_tps, member_settings_map)
            for delay in (*ANNOUNCE_RETRY_DELAYS, None):
                try:
                    await _send_to_guild(channel, visible_tps)
                    return
                except TRANSIENT_SEND_ERRORS as e:
                    if delay is None:
                        logger.error(f"Gave up announcing match {match_id} in guild {guild_id}: {e!r}")
                        return
                    logger.warning(f"Retrying match {match_id} in guild {guild_id} in {delay}s: {e!r}")
                except Exception as e:
                    logger.error(f"Failed to announce match {match_id} in guild {guild_id}: {e}")
                    return

                await asyncio.sleep(delay)
                try:
                    visible_tps = await _reload_visible(guild_id, visible_tps)
                except Exception as e:
                    logger.error(f"Dropped match {match_id} in guild {guild_id}; could not recheck visibility: {e}")
                    return

        await asyncio.gather(*(_announce_in_guild(gid, ch, tps) for gid, ch, tps in candidate_guilds))

    def _lookup_champ_emoji(self, emoji_map: dict, champ_name: str) -> str:
        champ_key = champ_name.replace(" ", "").replace("'", "")
        if champ_key in emoji_map:
            return emoji_map[champ_key]
        champ_key_lower = champ_key.lower()
        for k, v in emoji_map.items():
            if k.lower() == champ_key_lower:
                return v
        return f"*{champ_name}*"

    async def _format_player_stats(self, channel: discord.TextChannel, p: dict, game_info: dict, show_emojis: bool = True) -> tuple[str, str, str, tuple]:
        stats = p["stats"]
        acc_info = p["account_info"]
        discord_id = int(p["discord_id"])

        member = channel.guild.get_member(discord_id)
        if not member:
            try:
                member = await channel.guild.fetch_member(discord_id)
            except (discord.NotFound, discord.HTTPException):
                member = None
        display_name = member.display_name if member else acc_info.get("display", "Summoner")

        champ_name = stats["championName"]
        role = stats.get("individualPosition") or "UNKNOWN"
        image_data = (champ_name, role)

        emoji_map = getattr(self.bot, "app_emojis", {})
        champ_emoji = self._lookup_champ_emoji(emoji_map, champ_name)

        role_emoji_name = ROLE_EMOJI_MAP.get(role, "")
        role_emoji = emoji_map.get(role_emoji_name, "")

        if show_emojis:
            emoji_prefix = f"{champ_emoji} {role_emoji} "
        else:
            emoji_prefix = ""

        kills, deaths, assists = stats["kills"], stats["deaths"], stats["assists"]

        rank_str, lp = p["rank"]
        lp_delta = p.get("lp_delta")
        rank_change = p.get("rank_change")
        streak = p.get("streak")
        win = bool(stats.get("win"))

        formatted_rank = f"{format_rank_string(rank_str, lp, emoji_map, include_lp_for_non_apex=True)}{format_lp_delta(lp_delta)}"
        extras = []
        if rank_change == "promoted":
            extras.append("Promoted! 🎉")
        elif rank_change == "demoted":
            extras.append("Demoted 😢")
        if streak:
            extras.append(f"🔥 {streak}W" if win else f"🥶 {streak}L")
        extra_suffix = f" • {' • '.join(extras)}" if extras else ""

        region = acc_info.get("region", "na")
        gn = acc_info.get("game_name", "")
        tl = acc_info.get("tag_line", "")
        slug = f"{quote(gn, safe='')}-{quote(tl, safe='')}" if tl else quote(gn, safe="")

        riot_name_short = f"{gn}#{tl}"
        opgg_url = f"https://op.gg/summoners/{region}/{slug}"
        riot_name_long = f"[{riot_name_short}]({opgg_url})"

        line_long = (
            f"{emoji_prefix}**{display_name}** {riot_name_long}\n"
            f"└ `{kills}/{deaths}/{assists}` | {formatted_rank}{extra_suffix}"
        )

        line_short = (
            f"{emoji_prefix}**{display_name}** {riot_name_short}\n"
            f"└ `{kills}/{deaths}/{assists}` | {formatted_rank}{extra_suffix}"
        )

        return line_long, line_short, display_name, image_data

    def _get_log_link(self, match_id: str, base_p: dict, is_clash: bool) -> str:
        if is_clash:
            return ""
        try:
            team_val = base_p["stats"].get("teamId")
            position_val = base_p["stats"].get("teamPosition")
            log_participant = ROLE_LOG_MAP.get((team_val, position_val), base_p["stats"].get("participantId", 1))

            platform_part, game_id_part = match_id.split('_')
            log_region = REVERSE_PLATFORM_MAP.get(platform_part.lower(), platform_part.lower())

            log_url = f"https://www.leagueofgraphs.com/match/{log_region}/{game_id_part}#participant{log_participant}"
            return f"[League of Graphs]({log_url})"
        except Exception as e:
            logger.error(f"Failed to generate LoG link for {match_id}: {e}")
            return ""

    async def send_solo_announcement(
        self,
        channel: discord.TextChannel,
        match_id: str,
        match_data: dict,
        p: dict,
        get_image=None,
    ):
        game_info = match_data["info"]
        duration_s = parse_mongo_number(game_info.get("gameDuration", 0))
        duration_str = f"{duration_s // 60}m {duration_s % 60}s"
        start_ts = parse_mongo_number(game_info.get("gameStartTimestamp", 0)) // 1000
        is_clash = game_info.get("queueId") == 700

        stats = p["stats"]
        acc_info = p["account_info"]
        discord_id = int(p["discord_id"])

        member = channel.guild.get_member(discord_id)
        if not member:
            try:
                member = await channel.guild.fetch_member(discord_id)
            except (discord.NotFound, discord.HTTPException):
                member = None
        display_name = member.display_name if member else acc_info.get("display", "Summoner")

        team_id = stats["teamId"]
        team_members = [player for player in game_info["participants"] if player["teamId"] == team_id]
        team_kills = sum(player["kills"] for player in team_members)

        kills, deaths, assists = stats["kills"], stats["deaths"], stats["assists"]
        kp = ((kills + assists) / max(1, team_kills)) * 100 if team_kills > 0 else 0.0

        win = stats["win"]

        emoji_map = getattr(self.bot, "app_emojis", {})

        rank_str, lp = p["rank"]
        lp_delta = p.get("lp_delta")
        rank_change = p.get("rank_change")
        streak = p.get("streak")
        formatted_rank = f"{format_rank_string(rank_str, lp, emoji_map, include_lp_for_non_apex=True)}{format_lp_delta(lp_delta)}"

        region = acc_info.get("region", "na")
        gn = acc_info.get("game_name", "")
        tl = acc_info.get("tag_line", "")
        slug = f"{quote(gn, safe='')}-{quote(tl, safe='')}" if tl else quote(gn, safe="")

        riot_name_short = f"{gn}#{tl}"
        opgg_url = f"https://op.gg/summoners/{region}/{slug}"
        log_link_md = self._get_log_link(match_id, p, is_clash)

        if is_clash:
            title = f"{display_name} has just {'won 🎉' if win else 'lost 😢'} in Clash!"
        elif rank_change == "promoted":
            title = f"{display_name} has promoted to {format_rank_label(rank_str)}! 🎉"
        elif rank_change == "demoted":
            title = f"{display_name} has demoted to {format_rank_label(rank_str)}! 😢"
        else:
            title = f"{display_name} has just {'won 🎉' if win else 'lost 😢'}!"

        color = discord.Color.green() if win else discord.Color.red()

        streak_line = ""
        if streak:
            if win:
                streak_line = f"**Streak:** 🔥 {streak}-Game Win Streak\n"
            else:
                streak_line = f"**Streak:** 🥶 {streak}-Game Loss Streak\n"

        desc = (
            f"**KDA:** `{kills}/{deaths}/{assists}`  |  **KP:** `{kp:.1f}%`\n"
            f"**Rank:** {formatted_rank}\n"
            f"**Duration:** {duration_str}\n"
            f"**Started:** <t:{start_ts}:R>\n"
            f"{streak_line}"
        )

        embed = discord.Embed(title=_truncate(title, 256), description=desc, color=color)

        links_value = f"[{riot_name_short}]({opgg_url})"
        if log_link_md:
            links_value += f" • {log_link_md}"

        embed.add_field(name="\u200b", value=_truncate(links_value, 1024), inline=False)

        champ_name = stats["championName"]
        role = stats.get("individualPosition") or "UNKNOWN"

        if get_image is not None:
            img_bytes = await get_image([(champ_name, role)])
        else:
            img_bytes = await asyncio.to_thread(make_grouped_champion_images, [(champ_name, role)])
        file = discord.File(img_bytes, filename="grouped_champs.png")
        embed.set_thumbnail(url="attachment://grouped_champs.png")

        await channel.send(embed=embed, file=file)

    async def send_grouped_announcement(
        self,
        channel: discord.TextChannel,
        match_id: str,
        match_data: dict,
        participants: list,
        get_image=None,
    ):
        game_info = match_data["info"]

        duration_s = parse_mongo_number(game_info.get("gameDuration", 0))
        duration_str = f"{duration_s // 60}m {duration_s % 60}s"
        start_ts = parse_mongo_number(game_info.get("gameStartTimestamp", 0)) // 1000
        is_clash = game_info.get("queueId") == 700

        player_lines_long, player_lines_short, image_data, display_names = [], [], [], []
        win = participants[0]["stats"]["win"]

        for p in participants:
            l_long, l_short, name, img_tuple = await self._format_player_stats(channel, p, game_info, show_emojis=False)
            player_lines_long.append(l_long)
            player_lines_short.append(l_short)
            display_names.append(name)
            image_data.append(img_tuple)

        title_names = format_names(display_names)
        if is_clash:
            title = f"{title_names} have just {'won 🎉' if win else 'lost'} in Clash!"
        else:
            title = f"{title_names} {'has' if len(display_names)==1 else 'have'} just {'won 🎉' if win else 'lost'}!"

        color = discord.Color.green() if win else discord.Color.red()
        log_link_md = self._get_log_link(match_id, participants[0], is_clash)

        embed = discord.Embed(title=_truncate(title, 256), color=color)

        desc = "\n".join(player_lines_long)
        if len(desc) > 4096:
            desc = "\n".join(player_lines_short)
        embed.description = _truncate(desc, 4096)

        footer_val = f"**Duration:** {duration_str}\n**Started:** <t:{start_ts}:R>"
        if log_link_md:
            footer_val += f"\n{log_link_md}"
        embed.add_field(name="\u200b", value=_truncate(footer_val, 1024), inline=False)

        if get_image is not None:
            img_bytes = await get_image(image_data)
        else:
            img_bytes = await asyncio.to_thread(make_grouped_champion_images, image_data)
        file = discord.File(img_bytes, filename="grouped_champs.png")
        embed.set_thumbnail(url="attachment://grouped_champs.png")

        await channel.send(embed=embed, file=file)

    async def send_showdown_announcement(
        self,
        channel: discord.TextChannel,
        match_id: str,
        match_data: dict,
        team_a: list,
        team_b: list,
        get_image=None,
    ):
        game_info = match_data["info"]

        duration_s = parse_mongo_number(game_info.get("gameDuration", 0))
        duration_str = f"{duration_s // 60}m {duration_s % 60}s"
        start_ts = parse_mongo_number(game_info.get("gameStartTimestamp", 0)) // 1000
        is_clash = game_info.get("queueId") == 700

        win_team = team_a if team_a[0]["stats"]["win"] else team_b
        lose_team = team_b if team_a[0]["stats"]["win"] else team_a

        win_lines_long, win_lines_short = [], []
        lose_lines_long, lose_lines_short = [], []
        win_names, lose_names = [], []
        winner_images = []

        for p in win_team:
            l_long, l_short, name, img_tuple = await self._format_player_stats(channel, p, game_info, show_emojis=True)
            win_lines_long.append(l_long)
            win_lines_short.append(l_short)
            win_names.append(name)
            winner_images.append(img_tuple)

        for p in lose_team:
            l_long, l_short, name, _ = await self._format_player_stats(channel, p, game_info, show_emojis=True)
            lose_lines_long.append(l_long)
            lose_lines_short.append(l_short)
            lose_names.append(name)

        win_str = format_names(win_names)
        lose_str = format_names(lose_names)
        verb = "has" if len(win_names) == 1 else "have"

        if is_clash:
            title = f"{win_str} {verb} just beat {lose_str} in Clash!"
        else:
            title = f"{win_str} {verb} just beat {lose_str}!"

        embed = discord.Embed(title=_truncate(title, 256), color=discord.Color.gold())

        win_val = "\n".join(win_lines_long)
        if len(win_val) > 1024:
            win_val = _truncate("\n".join(win_lines_short), 1024)

        lose_val = "\n".join(lose_lines_long)
        if len(lose_val) > 1024:
            lose_val = _truncate("\n".join(lose_lines_short), 1024)

        embed.add_field(name="🏆 Winners", value=win_val, inline=False)
        embed.add_field(name="💀 Losers", value=lose_val, inline=False)

        log_link_md = self._get_log_link(match_id, win_team[0], is_clash)
        footer_val = f"**Duration:** {duration_str}\n**Started:** <t:{start_ts}:R>"
        if log_link_md:
            footer_val += f"\n{log_link_md}"
        embed.add_field(name="\u200b", value=_truncate(footer_val, 1024), inline=False)

        if get_image is not None:
            img_bytes = await get_image(winner_images)
        else:
            img_bytes = await asyncio.to_thread(make_grouped_champion_images, winner_images)
        file = discord.File(img_bytes, filename="grouped_champs.png")
        embed.set_thumbnail(url="attachment://grouped_champs.png")

        await channel.send(embed=embed, file=file)

    @match_history_poll.before_loop
    async def before_poll(self):
        await self.bot.wait_until_ready()
        await self._restore_active_games()

async def setup(bot):
    await bot.add_cog(Matches(bot))