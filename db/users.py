from datetime import datetime, timezone
from db.mongo import users_collection

async def get_user(discord_id: str):
    return await users_collection.find_one({"_id": str(discord_id)})

async def get_user_by_puuid(puuid: str):
    return await users_collection.find_one({"accounts.puuid": puuid})

async def add_account(discord_id: str | int, account_data: dict) -> bool:
    now = datetime.now(timezone.utc)
    doc = {**account_data, "verified_at": now}
    user_id = str(discord_id)
    puuid = doc["puuid"]

    # 1. Atomically append to an existing user only if this PUUID isn't already linked
    result = await users_collection.update_one(
        {"_id": user_id, "accounts.puuid": {"$ne": puuid}},
        {"$push": {"accounts": doc}},
    )
    if result.modified_count > 0:
        return True

    # 2. If the user already has this PUUID, do nothing (prevents duplicates)
    existing = await users_collection.find_one(
        {"_id": user_id, "accounts.puuid": puuid},
        {"_id": 1},
    )
    if existing:
        return False

    # 3. Brand-new user document
    upsert_result = await users_collection.update_one(
        {"_id": user_id},
        {"$setOnInsert": {"created_at": now, "accounts": [doc]}},
        upsert=True,
    )
    if upsert_result.upserted_id is not None:
        return True

    # 4. Concurrent insert raced ahead of step 3; retry atomic push once
    retry_result = await users_collection.update_one(
        {"_id": user_id, "accounts.puuid": {"$ne": puuid}},
        {"$push": {"accounts": doc}},
    )
    return retry_result.modified_count > 0

async def update_account_rank(discord_id: int, puuid: str, rank: str, lp: int):
    """Updates the last known rank and LP for a specific account."""
    await users_collection.update_one(
        {"_id": str(discord_id), "accounts.puuid": puuid},
        {"$set": {
            "accounts.$.last_rank": rank, 
            "accounts.$.last_lp": lp
        }}
    )

async def remove_account(discord_id: int, puuid: str):
    """Removes a specific account from a user's linked accounts list using its PUUID."""
    await users_collection.update_one(
        {"_id": str(discord_id)}, # Make sure _id is converted to a string!
        {"$pull": {"accounts": {"puuid": puuid}}}
    )

async def update_account_name(discord_id: int | str, puuid: str, game_name: str, tag_line: str, display: str) -> bool:
    """Updates the Riot ID (Name#Tag) for a specific linked account if changed."""
    result = await users_collection.update_one(
        {
            "_id": str(discord_id),
            "accounts": {"$elemMatch": {"puuid": puuid, "display": {"$ne": display}}},
        },
        {"$set": {
            "accounts.$.game_name": game_name,
            "accounts.$.tag_line": tag_line,
            "accounts.$.display": display
        }}
    )
    return result.modified_count > 0