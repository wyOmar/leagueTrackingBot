"""
Refetch matches saved without scoreboard stats (CS, gold, damage, vision, objectives) from Riot.

Dry run by default. Pass --apply to write.

    python -m scripts.backfill_match_stats [--apply]
"""
import argparse
import asyncio

from db.matches import _slim_match_data
from db.mongo import client, matches_collection
from utils.riot_client import riot_client

SECONDS_BETWEEN_REQUESTS = 4  # Leave most of the Riot rate limit to the running bot


async def main(apply: bool):
    docs = await matches_collection.find(
        {"info.participants.goldEarned": {"$exists": False}}, {"tracked_puuids": 1}
    ).to_list(length=None)
    print(f"{len(docs)} match(es) missing scoreboard stats.")
    if not apply:
        docs = docs[:3]
        print(f"Dry run: checking {len(docs)} without writing. Pass --apply to update all.")

    done = failed = 0
    for doc in docs:
        match_id = doc["_id"]
        try:
            match = await riot_client.get_match(match_id.split("_")[0], match_id)
            info = _slim_match_data(match)["info"]
            if not set(doc["tracked_puuids"]) <= {p.get("puuid") for p in info["participants"]}:
                raise ValueError("tracked players missing from Riot's response")
            if apply:
                await matches_collection.update_one(
                    {"_id": match_id},
                    {"$set": {"info.participants": info["participants"], "info.teams": info["teams"]}},
                )
            done += 1
        except Exception as e:
            failed += 1
            print(f"{match_id}: {e}")
        await asyncio.sleep(SECONDS_BETWEEN_REQUESTS)
    print(f"{'Updated' if apply else 'Would update'} {done}, failed {failed}.")

    await riot_client.close()
    client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    asyncio.run(main(parser.parse_args().apply))
