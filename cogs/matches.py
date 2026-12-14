import discord
from discord.ext import commands, tasks
import asyncio
from collections import OrderedDict
import logging
import time
from urllib.parse import quote

from utils.riot_client import riot_client
from db.mongo import users_collection, guilds_collection, members_collection
from db import matches as db_matches
from db import users
from config import QUEUE_ID_MAP, PLATFORM_MAP

from utils.image_generator import make_grouped_champion_images
from utils.helpers import format_rank_string

logger = logging.getLogger("MatchesCog")

ACTIVE_GAME_TTL_SECONDS = 3 * 60 * 60  # Evict stale active_games entries after 3 hours
MAX_ANNOUNCED_CACHE = 2000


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
        self.announced_matches[match_id] = None
        self.announced_matches.move_to_end(match_id)
        while len(self.announced_matches) > MAX_ANNOUNCED_CACHE:
            self.announced_matches.popitem(last=False)

    def add_active_game(self, puuid: str, game_data: dict):
        existing = self.active_games.get(puuid)
        if existing and existing.get("game_id") == game_data.get("game_id"):
            added_at = existing.get("added_at", time.monotonic())
        else:
            added_at = time.monotonic()
        self.active_games[puuid] = {**game_data, "added_at": added_at}

    @tasks.loop(seconds=45)
    async def match_history_poll(self):
        now = time.monotonic()
        to_remove_active: list[tuple[str, object]] = []

        for puuid, info in list(self.active_games.items()):
            game_id = info.get("game_id")
            platform = info.get("platform")
            if not game_id or not platform:
                to_remove_active.append((puuid, game_id))
                continue

            if now - info.get("added_at", now) > ACTIVE_GAME_TTL_SECONDS:
                logger.info(f"Evicting stale active game {game_id} for {puuid} after TTL.")
                to_remove_active.append((puuid, game_id))
                continue

            expected_match_id = f"{platform.upper()}_{game_id}"
            if expected_match_id in self.announced_matches:
                to_remove_active.append((puuid, game_id))
                continue

            try:
                recent_matches = await riot_client.get_recent_matches(platform, puuid, count=3)
                matched_id = next(
                    (mid for mid in recent_matches if mid.upper() == expected_match_id),
                    None,
                )
                if not matched_id:
                    continue

                if matched_id in self.announced_matches:
                    to_remove_active.append((puuid, game_id))
                    continue

                match_data = await riot_client.get_match(platform, matched_id)

                game_info = match_data.get("info", {})
                game_duration = parse_mongo_number(game_info.get("gameDuration", 0))
                participants = game_info.get("participants", [])
                early_surrender = bool(participants and participants[0].get("gameEndedInEarlySurrender"))
                if game_duration < 210 or early_surrender:
                    logger.info(f"Match {matched_id} was a remake. Skipping announcement.")
                    self._mark_announced(matched_id)
                    to_remove_active.append((puuid, game_id))
                    continue

                await self.process_and_announce_match(matched_id, match_data)
                to_remove_active.append((puuid, game_id))

            except Exception as e:
                logger.error(f"Error polling match history for {puuid}: {e}")

            await asyncio.sleep(0.5)

        for puuid, finished_game_id in to_remove_active:
            current = self.active_games.get(puuid)
            if current and current.get("game_id") == finished_game_id:
                self.active_games.pop(puuid, None)

    async def process_and_announce_match(self, match_id: str, match_data: dict):
        queue_id = match_data["info"]["queueId"]
        participants = match_data["info"]["participants"]
        participant_puuids = [p["puuid"] for p in participants if p.get("puuid")]

        matched_users = await users_collection.find(
            {"accounts.puuid": {"$in": participant_puuids}}
        ).to_list(length=None)

        puuid_to_owner: dict[str, tuple[str, dict]] = {}
        for user in matched_users:
            for acc in user.get("accounts", []):
                acc_puuid = acc.get("puuid")
                if acc_puuid:
                    puuid_to_owner[acc_puuid] = (user["_id"], dict(acc))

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

        is_new_match = await db_matches.save_match(match_data, tracked_puuids)
        self._mark_announced(match_id)
        if not is_new_match:
            logger.info(f"Match {match_id} already saved in DB. Skipping duplicate announcement.")
            return

        # Check for Riot ID name changes and fetch rank ONCE per tracked participant before fanning out across guilds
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

            platform = acc_info.get("platform")
            rank_result = await riot_client.get_rank(platform, tp["puuid"]) if platform else None
            if rank_result is not None:
                rank_str, lp = rank_result
                await users.update_account_rank(tp["discord_id"], tp["puuid"], rank_str, lp)
                tp["rank"] = (rank_str, lp)
            else:
                tp["rank"] = (acc_info.get("last_rank", "Unranked"), acc_info.get("last_lp", 0))

        guild_configs = await guilds_collection.find(
            {"announcement_channel_id": {"$ne": None}}
        ).to_list(length=None)

        for guild_config in guild_configs:
            try:
                guild_id = int(guild_config["_id"])
                channel_id = guild_config["announcement_channel_id"]
                allowed_queues = guild_config.get("announced_queue_ids", [])

                if queue_id not in allowed_queues:
                    continue

                channel = self.bot.get_channel(channel_id)
                if not channel:
                    continue

                visible_participants = []
                for tp in tracked_participants:
                    # Settings persist after a member leaves, so skip anyone not currently in the guild
                    if not channel.guild.get_member(int(tp["discord_id"])):
                        continue
                    member_setting = await members_collection.find_one({"_id": f"{guild_id}_{tp['discord_id']}"})
                    if member_setting:
                        if not member_setting.get("enabled", True):
                            continue
                        if not (member_setting.get("account_visibility") or {}).get(tp["puuid"], True):
                            continue
                    visible_participants.append(tp)

                if visible_participants:
                    teams = {}
                    for tp in visible_participants:
                        team_id = tp["stats"].get("teamId")
                        teams.setdefault(team_id, []).append(tp)

                    if len(teams) == 1:
                        team_players = list(teams.values())[0]
                        if len(team_players) == 1:
                            await self.send_solo_announcement(channel, match_id, match_data, team_players[0])
                        else:
                            await self.send_grouped_announcement(channel, match_id, match_data, team_players)
                    elif len(teams) == 2:
                        team_a, team_b = list(teams.values())
                        await self.send_showdown_announcement(channel, match_id, match_data, team_a, team_b)
                    else:
                        await self.send_grouped_announcement(channel, match_id, match_data, visible_participants)
            except Exception as e:
                logger.error(f"Failed to announce match {match_id} in guild {guild_config.get('_id')}: {e}")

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

        role_emoji_map = {"TOP": "Top_icon", "JUNGLE": "Jungle_icon", "MIDDLE": "Middle_icon", "BOTTOM": "Bottom_icon", "UTILITY": "Support_icon"}
        role_emoji_name = role_emoji_map.get(role, "")
        role_emoji = emoji_map.get(role_emoji_name, "")

        if show_emojis:
            emoji_prefix = f"{champ_emoji} {role_emoji} "
        else:
            emoji_prefix = ""

        kills, deaths, assists = stats["kills"], stats["deaths"], stats["assists"]

        rank_str, lp = p["rank"]
        formatted_rank = format_rank_string(rank_str, lp, emoji_map, include_lp_for_non_apex=True)

        region = acc_info.get("region", "na")
        gn = acc_info.get("game_name", "")
        tl = acc_info.get("tag_line", "")
        slug = f"{quote(gn, safe='')}-{quote(tl, safe='')}" if tl else quote(gn, safe="")

        riot_name_short = f"{gn}#{tl}"
        opgg_url = f"https://op.gg/summoners/{region}/{slug}"
        riot_name_long = f"[{riot_name_short}]({opgg_url})"

        line_long = (
            f"{emoji_prefix}**{display_name}** {riot_name_long}\n"
            f"└ `{kills}/{deaths}/{assists}` | {formatted_rank}"
        )

        line_short = (
            f"{emoji_prefix}**{display_name}** {riot_name_short}\n"
            f"└ `{kills}/{deaths}/{assists}` | {formatted_rank}"
        )

        return line_long, line_short, display_name, image_data

    def _get_log_link(self, match_id: str, base_p: dict, is_clash: bool) -> str:
        if is_clash:
            return ""
        try:
            reverse_platform_map = {v: k for k, v in PLATFORM_MAP.items()}
            role_map = {
                (100, "TOP"): 1, (100, "JUNGLE"): 2, (100, "MIDDLE"): 3, (100, "BOTTOM"): 4, (100, "UTILITY"): 5,
                (200, "TOP"): 6, (200, "JUNGLE"): 7, (200, "MIDDLE"): 8, (200, "BOTTOM"): 9, (200, "UTILITY"): 10
            }
            team_val = base_p["stats"].get("teamId")
            position_val = base_p["stats"].get("teamPosition")
            log_participant = role_map.get((team_val, position_val), base_p["stats"].get("participantId", 1))

            platform_part, game_id_part = match_id.split('_')
            log_region = reverse_platform_map.get(platform_part.lower(), platform_part.lower())

            log_url = f"https://www.leagueofgraphs.com/match/{log_region}/{game_id_part}#participant{log_participant}"
            return f"[League of Graphs]({log_url})"
        except Exception as e:
            logger.error(f"Failed to generate LoG link for {match_id}: {e}")
            return ""

    async def send_solo_announcement(self, channel: discord.TextChannel, match_id: str, match_data: dict, p: dict):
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
        formatted_rank = format_rank_string(rank_str, lp, emoji_map, include_lp_for_non_apex=True)

        region = acc_info.get("region", "na")
        gn = acc_info.get("game_name", "")
        tl = acc_info.get("tag_line", "")
        slug = f"{quote(gn, safe='')}-{quote(tl, safe='')}" if tl else quote(gn, safe="")

        riot_name_short = f"{gn}#{tl}"
        opgg_url = f"https://op.gg/summoners/{region}/{slug}"
        log_link_md = self._get_log_link(match_id, p, is_clash)

        if is_clash:
            title = f"{display_name} has just {'won 🎉' if win else 'lost 😢'} in Clash!"
        else:
            title = f"{display_name} has just {'won 🎉' if win else 'lost 😢'}!"

        color = discord.Color.green() if win else discord.Color.red()

        desc = (
            f"**KDA:** `{kills}/{deaths}/{assists}`  |  **KP:** `{kp:.1f}%`\n"
            f"**Rank:** {formatted_rank}\n"
            f"**Duration:** {duration_str}\n"
            f"**Started:** <t:{start_ts}:R>\n"
        )

        embed = discord.Embed(title=_truncate(title, 256), description=desc, color=color)

        links_value = f"[{riot_name_short}]({opgg_url})"
        if log_link_md:
            links_value += f" • {log_link_md}"

        embed.add_field(name="\u200b", value=_truncate(links_value, 1024), inline=False)

        champ_name = stats["championName"]
        role = stats.get("individualPosition") or "UNKNOWN"

        img_bytes = await asyncio.to_thread(make_grouped_champion_images, [(champ_name, role)])
        file = discord.File(img_bytes, filename="grouped_champs.png")
        embed.set_thumbnail(url="attachment://grouped_champs.png")

        await channel.send(embed=embed, file=file)

    async def send_grouped_announcement(self, channel: discord.TextChannel, match_id: str, match_data: dict, participants: list):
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

        img_bytes = await asyncio.to_thread(make_grouped_champion_images, image_data)
        file = discord.File(img_bytes, filename="grouped_champs.png")
        embed.set_thumbnail(url="attachment://grouped_champs.png")

        await channel.send(embed=embed, file=file)

    async def send_showdown_announcement(self, channel: discord.TextChannel, match_id: str, match_data: dict, team_a: list, team_b: list):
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

        img_bytes = await asyncio.to_thread(make_grouped_champion_images, winner_images)
        file = discord.File(img_bytes, filename="grouped_champs.png")
        embed.set_thumbnail(url="attachment://grouped_champs.png")

        await channel.send(embed=embed, file=file)

    @match_history_poll.before_loop
    async def before_poll(self):
        await self.bot.wait_until_ready()

async def setup(bot):
    await bot.add_cog(Matches(bot))