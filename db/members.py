from datetime import datetime, timezone
from pymongo import ReturnDocument
from db.mongo import members_collection

async def get_settings(guild_id: int, discord_id: int) -> dict:
    """Fetch user settings for a specific guild, defaulting to enabled."""
    doc_id = f"{guild_id}_{discord_id}"
    config = await members_collection.find_one({"_id": doc_id})
    if not config:
        return {
            "_id": doc_id,
            "guild_id": str(guild_id),
            "discord_id": str(discord_id),
            "enabled": True,            # Default: Opted IN across all servers
            "account_visibility": {}    # Missing keys imply 'True' if 'enabled' is True
        }
    return config

async def get_settings_bulk(doc_ids: list[str]) -> dict[str, dict]:
    """Fetch member settings for multiple '{guild_id}_{discord_id}' keys in a single DB round-trip."""
    if not doc_ids:
        return {}
    unique_ids = list(dict.fromkeys(doc_ids))
    docs = await members_collection.find(
        {"_id": {"$in": unique_ids}},
        {"enabled": 1, "account_visibility": 1},
    ).to_list(length=None)
    return {doc["_id"]: doc for doc in docs}

async def set_global_toggle(guild_id: int, discord_id: int, enabled: bool) -> dict:
    """Toggle a user's master visibility switch for this guild and return the updated doc."""
    doc_id = f"{guild_id}_{discord_id}"
    now = datetime.now(timezone.utc)
    updated = await members_collection.find_one_and_update(
        {"_id": doc_id},
        {
            "$set": {
                "guild_id": str(guild_id),
                "discord_id": str(discord_id),
                "enabled": enabled,
                "updated_at": now
            },
            "$setOnInsert": {"created_at": now, "account_visibility": {}}
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return updated or {
        "_id": doc_id,
        "guild_id": str(guild_id),
        "discord_id": str(discord_id),
        "enabled": enabled,
        "account_visibility": {},
    }

async def set_account_toggle(guild_id: int, discord_id: int, puuid: str, enabled: bool) -> dict:
    """Toggle visibility for a specific account in this guild."""
    return await set_account_visibilities(guild_id, discord_id, {puuid: enabled})

async def set_account_visibilities(guild_id: int, discord_id: int, visibility_map: dict[str, bool]) -> dict:
    """Update visibility for multiple accounts in a single DB write and return the updated doc."""
    if not visibility_map:
        return await get_settings(guild_id, discord_id)
    doc_id = f"{guild_id}_{discord_id}"
    now = datetime.now(timezone.utc)
    set_fields = {
        "guild_id": str(guild_id),
        "discord_id": str(discord_id),
        "updated_at": now,
    }
    for puuid, enabled in visibility_map.items():
        set_fields[f"account_visibility.{puuid}"] = enabled

    updated = await members_collection.find_one_and_update(
        {"_id": doc_id},
        {
            "$set": set_fields,
            "$setOnInsert": {"created_at": now, "enabled": True}
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return updated or {
        "_id": doc_id,
        "guild_id": str(guild_id),
        "discord_id": str(discord_id),
        "enabled": True,
        "account_visibility": dict(visibility_map),
    }

async def delete_account_visibility(discord_id: int | str, puuid: str):
    """Delete an account's visibility setting in every server."""
    await members_collection.update_many(
        {"discord_id": str(discord_id)}, {"$unset": {f"account_visibility.{puuid}": ""}}
    )

async def delete_all_settings(discord_id: int | str):
    """Delete a user's settings in every server."""
    await members_collection.delete_many({"discord_id": str(discord_id)})

async def remove_member(guild_id: int, discord_id: int):
    """Deletes a user's local server settings when they leave the guild."""
    doc_id = f"{guild_id}_{discord_id}"
    await members_collection.delete_one({"_id": doc_id})