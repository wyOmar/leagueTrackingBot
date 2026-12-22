import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import tests  # noqa: F401
from cogs import matches


def http_error(cls, status):
    return cls(MagicMock(status=status, reason="test"), "test")


class AnnounceRetryTest(unittest.IsolatedAsyncioTestCase):
    async def announce(self, sends_by_guild):
        """Announce one match to several servers. Returns the send mocks and the retry waits."""
        channels = {gid: MagicMock(send=AsyncMock(side_effect=effects)) for gid, effects in sends_by_guild.items()}
        cog = matches.Matches.__new__(matches.Matches)
        cog.bot = MagicMock(get_channel=channels.get)

        async def send_solo(channel, *_):
            await channel.send()

        cog.send_solo_announcement = send_solo
        player = {"discord_id": "1", "puuid": "p", "stats": {"teamId": 100}}
        configs = [{"_id": str(gid), "announcement_channel_id": gid} for gid in channels]
        with (
            patch.object(matches.db_members, "get_settings_bulk", AsyncMock(return_value={})),
            patch.object(matches.asyncio, "sleep", AsyncMock()) as sleep,
            self.assertLogs("MatchesCog", "WARNING"),
        ):
            await cog._announce_to_guilds("NA1_1", {}, [player], configs)
        return {gid: ch.send.await_count for gid, ch in channels.items()}, [c.args[0] for c in sleep.await_args_list]

    async def test_outage_is_retried_only_where_it_failed(self):
        outage = http_error(discord.DiscordServerError, 503)
        sends, waits = await self.announce({10: [None], 20: [outage, outage, None]})
        self.assertEqual(sends, {10: 1, 20: 3})
        self.assertEqual(waits, [10, 30])

    async def test_missing_permission_is_not_retried(self):
        sends, waits = await self.announce({10: [http_error(discord.Forbidden, 403)]})
        self.assertEqual((sends, waits), ({10: 1}, []))

    async def test_gives_up_eventually(self):
        sends, waits = await self.announce({10: [TimeoutError()] * 10})
        self.assertEqual((sends, waits), ({10: 4}, [10, 30, 120]))
