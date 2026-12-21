import asyncio
from motor.motor_asyncio import AsyncIOMotorClient
from config import settings

# Initialize the async MongoDB client with warm pool & bounded timeouts
client = AsyncIOMotorClient(
    settings.MONGO_URI,
    minPoolSize=4,
    maxPoolSize=20,
    serverSelectionTimeoutMS=5000,
    connectTimeoutMS=5000,
    compressors=["zlib"],
)
db = client[settings.MONGO_DB_NAME]

# Collections
users_collection = db.users
guilds_collection = db.guild_configs
members_collection = db.guild_members
matches_collection = db.matches
verifications_collection = db.pending_verifications
active_games_collection = db.active_games

async def setup_indexes():
    """Create necessary DB indexes on bot startup."""
    existing_user_indexes, existing_match_indexes = await asyncio.gather(
        users_collection.index_information(),
        matches_collection.index_information(),
    )

    drop_ops = []
    if "discord_id_1" in existing_user_indexes:
        drop_ops.append(users_collection.drop_index("discord_id_1"))
    # _id on matches is already match_id, so a separate unique match_id index is redundant
    if "match_id_1" in existing_match_indexes:
        drop_ops.append(matches_collection.drop_index("match_id_1"))
    if drop_ops:
        await asyncio.gather(*drop_ops)

    await asyncio.gather(
        users_collection.create_index("accounts.puuid"),
        members_collection.create_index("guild_id"),
        matches_collection.create_index(
            [("tracked_puuids", 1), ("info.queueId", 1), ("info.gameEndTimestamp", -1)],
            name="tracked_puuids_queue_end_idx",
        ),
        verifications_collection.create_index("discord_id"),
        # TTL Index for pending verifications (expires after 600 seconds / 10 mins)
        verifications_collection.create_index("expires_at", expireAfterSeconds=0),
        # Matches ACTIVE_GAME_TTL_SECONDS in cogs/matches.py
        active_games_collection.create_index("added_at", expireAfterSeconds=3 * 60 * 60),
    )