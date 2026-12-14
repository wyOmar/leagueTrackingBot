from datetime import datetime, timezone, timedelta
import random
import uuid
from pymongo import DeleteMany, InsertOne
from db.mongo import verifications_collection

def _build_challenge_doc(
    discord_id: str | int,
    puuid: str,
    region: str,
    platform: str,
    game_name: str,
    tag_line: str,
    exclude_icon: int | None = None,
) -> tuple[int, str, dict]:
    # Pick a random starter profile icon (1-28), excluding the account's current icon
    candidates = [i for i in range(1, 29) if i != exclude_icon]
    target_icon = random.choice(candidates)
    challenge_id = f"{discord_id}_{puuid}_{uuid.uuid4().hex[:8]}"
    now = datetime.now(timezone.utc)

    doc = {
        "_id": challenge_id,
        "discord_id": str(discord_id),
        "puuid": puuid,
        "region": region,
        "platform": platform,
        "game_name": game_name,
        "tag_line": tag_line,
        "target_icon_id": target_icon,
        "created_at": now,
        "expires_at": now + timedelta(minutes=10),
        "attempts": 0
    }
    return target_icon, challenge_id, doc

async def create_challenge(
    discord_id: str | int,
    puuid: str,
    region: str,
    platform: str,
    game_name: str,
    tag_line: str,
    exclude_icon: int | None = None,
) -> tuple[int, str]:
    target_icon, challenge_id, doc = _build_challenge_doc(
        discord_id, puuid, region, platform, game_name, tag_line, exclude_icon=exclude_icon
    )
    await verifications_collection.insert_one(doc)
    return target_icon, challenge_id

async def replace_user_challenge(
    discord_id: str | int,
    puuid: str,
    region: str,
    platform: str,
    game_name: str,
    tag_line: str,
    exclude_icon: int | None = None,
) -> tuple[int, int, str]:
    """Delete any prior challenges for this user and insert a new one in a single DB round-trip."""
    target_icon, challenge_id, doc = _build_challenge_doc(
        discord_id, puuid, region, platform, game_name, tag_line, exclude_icon=exclude_icon
    )
    result = await verifications_collection.bulk_write(
        [
            DeleteMany({"discord_id": str(discord_id)}),
            InsertOne(doc),
        ],
        ordered=True,
    )
    return result.deleted_count, target_icon, challenge_id

async def get_challenge(discord_id: str | int):
    # Grab the most recent pending challenge for this user
    return await verifications_collection.find_one(
        {"discord_id": str(discord_id)},
        sort=[("created_at", -1)],
    )

async def get_challenge_by_id(challenge_id: str, projection: dict | None = None):
    return await verifications_collection.find_one({"_id": challenge_id}, projection)

async def delete_challenge(challenge_id: str):
    await verifications_collection.delete_one({"_id": challenge_id})

async def delete_user_challenges(discord_id: str | int) -> int:
    result = await verifications_collection.delete_many({"discord_id": str(discord_id)})
    return result.deleted_count

async def increment_attempts(challenge_id: str):
    await verifications_collection.update_one(
        {"_id": challenge_id},
        {"$inc": {"attempts": 1}}
    )