from datetime import datetime, timezone
from pymongo import UpdateOne
from db.mongo import active_games_collection


async def save_active_games(games: dict[str, dict]):
    """Persist newly tracked games so results of games that end during a restart still get announced."""
    now = datetime.now(timezone.utc)
    await active_games_collection.bulk_write(
        [
            UpdateOne(
                {"_id": match_key},
                {
                    "$setOnInsert": {
                        "game_id": info["game_id"],
                        "platform": info["platform"],
                        "queue_id": info["queue_id"],
                        "puuids": info["puuids"],
                        "added_at": now,
                    }
                },
                upsert=True,
            )
            for match_key, info in games.items()
        ],
        ordered=False,
    )


async def load_active_games() -> list[dict]:
    return await active_games_collection.find({}).to_list(length=None)


async def delete_active_games(match_keys: list[str]):
    await active_games_collection.delete_many({"_id": {"$in": match_keys}})
