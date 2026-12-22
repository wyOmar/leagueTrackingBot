from datetime import datetime, timezone, timedelta
from config import QUEUE_SOLO
from db.mongo import matches_collection

_PARTICIPANT_SUMMARY_FIELDS = (
    "puuid",
    "riotIdGameName",
    "riotIdTagline",
    "championName",
    "championId",
    "teamId",
    "teamPosition",
    "individualPosition",
    "win",
    "kills",
    "deaths",
    "assists",
    "gameEndedInEarlySurrender",
    # Scoreboard fields read by external consumers of this collection
    "champLevel",
    "totalMinionsKilled",
    "neutralMinionsKilled",
    "goldEarned",
    "totalDamageDealtToChampions",
    "totalDamageTaken",
    "damageDealtToTurrets",
    "damageDealtToObjectives",
    "visionScore",
    "wardsPlaced",
    "wardsKilled",
    "detectorWardsPlaced",
    "totalTimeSpentDead",
    "timeCCingOthers",
    "wasAfk",
)

_INFO_SUMMARY_FIELDS = (
    "gameId",
    "platformId",
    "queueId",
    "gameDuration",
    "gameStartTimestamp",
    "gameEndTimestamp",
)


def _slim_match_data(match_data: dict) -> dict:
    """Keep compact match summary fields needed for winrate, KDA, champ pool, and scoreboard stats."""
    info = match_data.get("info") or {}
    slim_info = {k: info[k] for k in _INFO_SUMMARY_FIELDS if k in info}
    slim_info["participants"] = [
        {k: p[k] for k in _PARTICIPANT_SUMMARY_FIELDS if k in p}
        for p in info.get("participants", [])
        if isinstance(p, dict)
    ]
    slim_info["teams"] = [
        {
            "teamId": t.get("teamId"),
            "win": t.get("win"),
            "objectives": {
                name: {"kills": obj.get("kills", 0)}
                for name, obj in (t.get("objectives") or {}).items()
            },
        }
        for t in info.get("teams", [])
    ]
    return {
        "metadata": {"matchId": match_data["metadata"]["matchId"]},
        "info": slim_info,
    }


async def save_match(match_data: dict, tracked_puuids: list[str]) -> bool:
    """
    Save a slim match summary globally. Returns True while the match still needs announcing, so a
    failure between saving and announcing can be retried.
    """
    match_id = match_data["metadata"]["matchId"]
    doc = {
        **_slim_match_data(match_data),
        "tracked_puuids": list(tracked_puuids),
        "match_id": match_id,
        "created_at": datetime.now(timezone.utc),
        "announce_pending": True,
    }

    result = await matches_collection.update_one(
        {"_id": match_id},
        {"$setOnInsert": doc},
        upsert=True
    )
    if result.upserted_id is not None:
        return True
    pending = await matches_collection.find_one({"_id": match_id, "announce_pending": True}, {"_id": 1})
    return pending is not None


async def mark_match_announced(match_id: str):
    await matches_collection.update_one({"_id": match_id}, {"$unset": {"announce_pending": ""}})


async def forget_player(puuid: str):
    """Delete matches saved only for this player, and remove their Riot ID from everyone else's."""
    await matches_collection.delete_many({"tracked_puuids": [puuid]})
    await matches_collection.update_many(
        {"info.participants.puuid": puuid},
        {
            "$pull": {"tracked_puuids": puuid},
            "$unset": {
                "info.participants.$[player].puuid": "",
                "info.participants.$[player].riotIdGameName": "",
                "info.participants.$[player].riotIdTagline": "",
            },
        },
        array_filters=[{"player.puuid": puuid}],
    )


async def get_match(match_id: str):
    return await matches_collection.find_one({"_id": match_id})


def _parse_number(val) -> int:
    if val is None:
        return 0
    if isinstance(val, dict):
        return int(val.get("$numberLong", val.get("$numberInt", 0)))
    return int(val)


async def get_solo_streak(
    puuids: list[str],
    current_match_id: str,
    current_win: bool,
    current_end_ts: int | None = None,
    max_scan: int = 100,
) -> int:
    """Count consecutive Solo/Duo (420) matches with outcome `current_win` across all `puuids`."""
    puuid_set = {p for p in puuids if p}
    if not puuid_set:
        return 1

    query: dict = {
        "tracked_puuids": {"$in": list(puuid_set)},
        "info.queueId": QUEUE_SOLO,
        "_id": {"$ne": current_match_id},
    }
    if current_end_ts:
        query["info.gameEndTimestamp"] = {"$lte": current_end_ts}

    cursor = (
        matches_collection.find(
            query,
            {
                "_id": 0,
                "info.gameDuration": 1,
                "info.participants.puuid": 1,
                "info.participants.win": 1,
                "info.participants.gameEndedInEarlySurrender": 1,
            },
        )
        .sort("info.gameEndTimestamp", -1)
        .limit(max_scan)
        .batch_size(20)
    )

    streak = 1
    try:
        async for doc in cursor:
            info = doc.get("info") or {}
            participants = info.get("participants") or []
            duration = _parse_number(info.get("gameDuration"))
            early_surrender = bool(participants and participants[0].get("gameEndedInEarlySurrender"))
            if duration < 210 or early_surrender:
                continue

            participant = next((p for p in participants if p.get("puuid") in puuid_set), None)
            if participant is None:
                continue

            if bool(participant.get("win")) == current_win:
                streak += 1
            else:
                break
    finally:
        await cursor.close()

    return streak

async def get_user_matches(puuids: list[str], limit: int = 5):
    """Fetch recent matches involving any of the user's PUUIDs."""
    cursor = matches_collection.find(
        {"tracked_puuids": {"$in": puuids}}
    ).sort("info.gameEndTimestamp", -1).limit(limit)
    return await cursor.to_list(length=limit)

async def get_user_stats(puuids: list[str], queue_id: int = None, days: int = 30):
    """Run an aggregation pipeline to get win rates and KDA over time."""
    cutoff_timestamp = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp() * 1000)
    
    match_filter = {
        "tracked_puuids": {"$in": puuids},
        "info.gameEndTimestamp": {"$gte": cutoff_timestamp}
    }
    if queue_id is not None:
        match_filter["info.queueId"] = queue_id
        
    pipeline = [
        {"$match": match_filter},
        {"$unwind": "$info.participants"},
        {"$match": {"info.participants.puuid": {"$in": puuids}}},
        {"$group": {
            "_id": None,
            "total_games": {"$sum": 1},
            "wins": {"$sum": {"$cond": ["$info.participants.win", 1, 0]}},
            "kills": {"$sum": "$info.participants.kills"},
            "deaths": {"$sum": "$info.participants.deaths"},
            "assists": {"$sum": "$info.participants.assists"},
        }},
        {"$project": {
            "_id": 0,
            "total_games": 1,
            "wins": 1,
            "losses": {"$subtract": ["$total_games", "$wins"]},
            "win_rate": {"$multiply": [{"$divide": ["$wins", "$total_games"]}, 100]},
            "kda": {"$divide": [{"$add": ["$kills", "$assists"]}, {"$max": ["$deaths", 1]}]},
        }}
    ]
    
    result = await matches_collection.aggregate(pipeline).to_list(length=1)
    return result[0] if result else None