from datetime import datetime, timezone
from db.mongo import guilds_collection

def _default_fields() -> dict:
    return {
        "dashboard_channel_id": None,
        "dashboard_message_id": None,
        "announcement_channel_id": None,
        "history_channel_id": None,
        "announced_queue_ids": [420, 440],
        "announce_name_changes": True,
    }

async def get_config(guild_id: int) -> dict:
    """Fetch guild config, returning defaults if not found."""
    config = await guilds_collection.find_one({"_id": str(guild_id)})
    if not config:
        return {"_id": str(guild_id), **_default_fields()}
    return config

async def ensure_config(guild_id: int):
    """Create a default guild config only if one does not already exist."""
    now = datetime.now(timezone.utc)
    await guilds_collection.update_one(
        {"_id": str(guild_id)},
        {
            "$setOnInsert": {
                **_default_fields(),
                "created_at": now,
                "updated_at": now,
            }
        },
        upsert=True
    )

async def update_config(guild_id: int, update_data: dict):
    """Update general config settings without mutating caller's dict."""
    now = datetime.now(timezone.utc)
    set_data = {**update_data, "updated_at": now}
    defaults = {**_default_fields(), "created_at": now}
    set_on_insert = {k: v for k, v in defaults.items() if k not in set_data}
    await guilds_collection.update_one(
        {"_id": str(guild_id)},
        {
            "$set": set_data,
            "$setOnInsert": set_on_insert
        },
        upsert=True
    )

async def add_queue(guild_id: int, queue_id: int):
    """Add a queue ID to the announced list without duplicates."""
    await guilds_collection.update_one(
        {"_id": str(guild_id)},
        {
            "$addToSet": {"announced_queue_ids": queue_id},
            "$set": {"updated_at": datetime.now(timezone.utc)},
            "$setOnInsert": {"created_at": datetime.now(timezone.utc)}
        },
        upsert=True
    )

async def remove_queue(guild_id: int, queue_id: int):
    """Remove a queue ID from the announced list."""
    await guilds_collection.update_one(
        {"_id": str(guild_id)},
        {
            "$pull": {"announced_queue_ids": queue_id},
            "$set": {"updated_at": datetime.now(timezone.utc)}
        }
    )