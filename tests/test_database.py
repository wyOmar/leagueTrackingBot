"""Runs against a real MongoDB. Set TEST_MONGO_URI to a throwaway server."""
import os
import unittest
from unittest.mock import AsyncMock, patch

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import PyMongoError

import tests  # noqa: F401
from db import matches, members, users


def match(match_id, end, tracked, results, duration=1800):
    return {
        "_id": match_id,
        "tracked_puuids": tracked,
        "info": {
            "queueId": 420,
            "gameDuration": duration,
            "gameEndTimestamp": end,
            "participants": [
                {"puuid": p, "riotIdGameName": p, "riotIdTagline": "NA1", "win": win, "kills": 5}
                for p, win in results.items()
            ],
        },
    }


@unittest.skipUnless(os.environ.get("TEST_MONGO_URI"), "TEST_MONGO_URI is not set")
class DatabaseTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        client = AsyncIOMotorClient(os.environ["TEST_MONGO_URI"])
        self.addCleanup(client.close)
        await client.drop_database("feedwatch_test")
        self.db = client.feedwatch_test
        for module, name in (
            (matches, "matches_collection"),
            (members, "members_collection"),
            (users, "users_collection"),
        ):
            collection = self.db[name]
            patcher = patch.object(module, name, collection)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def ids(self, name):
        return {doc["_id"] async for doc in self.db[name].find()}

    async def seed(self):
        await users.add_account(1, {"puuid": "main"})
        await users.add_account(1, {"puuid": "alt"})
        await users.add_account(2, {"puuid": "friend"})
        await members.set_account_visibilities(10, 1, {"main": False, "alt": False})
        await members.set_global_toggle(10, 2, False)
        await self.db.matches_collection.insert_many([
            match("SOLO", 1, ["main"], {"main": True, "stranger": False}),
            match("SHARED", 2, ["main", "friend"], {"main": True, "friend": True}),
            match("BEFORE_LINKING", 3, ["friend"], {"main": True, "friend": True}),
            match("ALT", 4, ["alt"], {"alt": True}),
        ])

    async def test_delete_account_removes_only_its_data(self):
        await self.seed()
        self.assertEqual((await users.delete_account(1, "main"))[1]["puuid"], "main")

        self.assertEqual(await self.ids("matches_collection"), {"SHARED", "BEFORE_LINKING", "ALT"})
        for match_id in ("SHARED", "BEFORE_LINKING"):
            doc = await matches.get_match(match_id)
            self.assertEqual(doc["tracked_puuids"], ["friend"])
            self.assertEqual(doc["info"]["participants"][0], {"win": True, "kills": 5})
            self.assertEqual(doc["info"]["participants"][1]["riotIdGameName"], "friend")
        self.assertEqual([a["puuid"] for a in (await users.get_user(1))["accounts"]], ["alt"])
        self.assertEqual((await members.get_settings(10, 1))["account_visibility"], {"alt": False})

    async def test_deleting_the_last_account_removes_the_profile(self):
        await self.seed()
        await users.delete_account(1, "main")
        await users.delete_account(1, "alt")
        self.assertEqual(await self.ids("users_collection"), {"2"})
        self.assertEqual(await self.ids("members_collection"), {"10_2"})

    async def test_interrupted_deletion_is_finished_later(self):
        await self.seed()
        broken = AsyncMock(side_effect=PyMongoError("down"))
        with (
            patch.object(members, "delete_account_visibility", broken),
            patch.object(members, "delete_all_settings", broken),
            self.assertLogs("Users", "WARNING"),
        ):
            await users.delete_account(1, "main")
            await users.delete_account(2, "friend")
        self.assertIn("10_2", await self.ids("members_collection"))

        await users.finish_pending_deletions()
        self.assertEqual((await members.get_settings(10, 1))["account_visibility"], {"alt": False})
        self.assertEqual((await users.get_user(1))["unlinked_puuids"], [])
        self.assertEqual(await self.ids("users_collection"), {"1"})
        self.assertEqual(await self.ids("members_collection"), {"10_1"})

    async def test_account_links_name_the_current_owner(self):
        await self.seed()
        links = await users.get_account_links(["main", "friend", "unknown"])
        self.assertEqual(links, {("1", "main"), ("1", "alt"), ("2", "friend")})

    async def test_cannot_delete_someone_elses_account(self):
        await self.seed()
        self.assertEqual(await users.delete_account(1, "friend"), (True, None))
        self.assertEqual(await users.delete_account(3, "friend"), (False, None))
        self.assertEqual(len(await self.ids("matches_collection")), 4)
        self.assertEqual(await self.ids("users_collection"), {"1", "2"})

    async def test_streak_skips_remakes_and_stops_at_a_loss(self):
        await self.db.matches_collection.insert_many([
            match("WIN_BEFORE_LOSS", 1, ["main"], {"main": True}),
            match("LOSS", 2, ["main"], {"main": False}),
            match("WIN", 3, ["main"], {"main": True}),
            match("REMAKE", 4, ["main"], {"main": False}, duration=120),
            match("ALT_WIN", 5, ["alt"], {"alt": True}),
            match("LATER", 9, ["main"], {"main": False}),
        ])
        self.assertEqual(await matches.get_solo_streak(["main", "alt"], "NOW", True, 6), 3)
