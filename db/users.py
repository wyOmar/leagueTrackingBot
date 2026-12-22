import logging
from datetime import datetime, timezone
from pymongo import UpdateOne
from pymongo.errors import PyMongoError
from db import matches, members
from db.mongo import users_collection

logger = logging.getLogger("Users")

async def get_user(discord_id: str | int, projection: dict | None = None):
    return await users_collection.find_one({"_id": str(discord_id)}, projection)

async def get_user_by_puuid(puuid: str, projection: dict | None = None):
    return await users_collection.find_one({"accounts.puuid": puuid}, projection)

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

async def update_account_rank(discord_id: int | str, puuid: str, rank: str, lp: int):
    """Updates the last known rank and LP for a specific account."""
    await users_collection.update_one(
        {"_id": str(discord_id), "accounts.puuid": puuid},
        {"$set": {
            "accounts.$.last_rank": rank, 
            "accounts.$.last_lp": lp
        }}
    )

async def bulk_update_account_ranks(updates: list[tuple[str | int, str, str, int]]):
    """Persist multiple (discord_id, puuid, rank, lp) rank updates in a single bulk_write."""
    if not updates:
        return
    ops = [
        UpdateOne(
            {"_id": str(discord_id), "accounts.puuid": puuid},
            {"$set": {"accounts.$.last_rank": rank, "accounts.$.last_lp": lp}},
        )
        for discord_id, puuid, rank, lp in updates
    ]
    await users_collection.bulk_write(ops, ordered=False)

async def remove_account(discord_id: int | str, puuid: str):
    """Removes a specific account from a user's linked accounts list using its PUUID."""
    await users_collection.update_one(
        {"_id": str(discord_id)}, # Make sure _id is converted to a string!
        {"$pull": {"accounts": {"puuid": puuid}}}
    )

async def get_account_links(puuids: list[str]) -> set[tuple[str, str]]:
    """Return the current `(discord_id, puuid)` links of the users who own these accounts."""
    docs = await users_collection.find(
        {"accounts.puuid": {"$in": puuids}}, {"accounts.puuid": 1}
    ).to_list(length=None)
    return {(doc["_id"], acc.get("puuid")) for doc in docs for acc in doc["accounts"]}

async def delete_account(discord_id: int | str, puuid: str) -> tuple[bool, dict | None]:
    """
    Unlink an account and delete the data saved for it. Returns `(had_any_accounts, removed_account)`.

    Matches go first so the user can retry a failure there. Settings go last, because a hidden account
    must never become visible while it is still linked. `unlinked_puuids` records what is left to clean.
    """
    user_id = str(discord_id)
    user = await get_user(user_id, {"accounts": 1})
    if not user or not user.get("accounts"):
        return False, None
    target_acc = next((acc for acc in user["accounts"] if acc.get("puuid") == puuid), None)
    if target_acc is None:
        return True, None

    await matches.forget_player(puuid)
    await users_collection.update_one(
        {"_id": user_id},
        {"$pull": {"accounts": {"puuid": puuid}}, "$addToSet": {"unlinked_puuids": puuid}},
    )
    try:
        await _finish_deletion(user_id)
    except PyMongoError as e:
        logger.warning(f"Could not delete settings for {user_id}; will retry within 12 hours: {e}")
    return True, target_acc

async def finish_pending_deletions():
    """Finish deletions that a database error or restart interrupted."""
    docs = await users_collection.find({"unlinked_puuids.0": {"$exists": True}}, {"_id": 1}).to_list(length=None)
    for doc in docs:
        await _finish_deletion(doc["_id"])

async def _finish_deletion(user_id: str):
    user = await get_user(user_id, {"accounts.puuid": 1, "unlinked_puuids": 1})
    if not user:
        return
    if not user.get("accounts"):
        await members.delete_all_settings(user_id)
        await users_collection.delete_one({"_id": user_id, "accounts": []})
        return
    linked = {acc.get("puuid") for acc in user["accounts"]}
    unlinked = user.get("unlinked_puuids", [])
    for puuid in unlinked:
        if puuid not in linked:  # Linked again since: keep its current settings
            await members.delete_account_visibility(user_id, puuid)
    await users_collection.update_one({"_id": user_id}, {"$pull": {"unlinked_puuids": {"$in": unlinked}}})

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