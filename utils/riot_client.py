import aiohttp
import asyncio
import json
import logging
import urllib.parse
from typing import Optional, Dict, Any
from config import settings, MATCH_REGION_MAP, CLUSTER_MAP

logger = logging.getLogger("RiotClient")

class StreamerModeException(Exception):
    """Raised when a player is in a game but has streamer-mode on."""
    pass

class RiotClient:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(RiotClient, cls).__new__(cls)
            cls._instance.session = None
            cls._instance._semaphore = None
            cls._instance._interactive_semaphore = None
            cls._instance._host_semaphores = {}
        return cls._instance

    def _get_semaphore(self, interactive: bool = False) -> asyncio.Semaphore:
        if interactive:
            if self._interactive_semaphore is None:
                self._interactive_semaphore = asyncio.Semaphore(10)
            return self._interactive_semaphore
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(25)
        return self._semaphore

    def _get_host_semaphore(self, host: str) -> asyncio.Semaphore:
        sem = self._host_semaphores.get(host)
        if sem is None:
            # Cap per-host in-flight burst (e.g. 40 na1 accounts won't fire all at once)
            sem = asyncio.Semaphore(12)
            self._host_semaphores[host] = sem
        return sem

    async def init_session(self):
        if self.session is None or self.session.closed:
            connector = aiohttp.TCPConnector(
                limit=60,
                limit_per_host=15,
                ttl_dns_cache=300,
                keepalive_timeout=120,
            )
            self.session = aiohttp.ClientSession(
                connector=connector,
                headers={"X-Riot-Token": settings.RIOT_API_KEY},
                timeout=aiohttp.ClientTimeout(total=15, connect=5, sock_read=10),
            )

    async def close(self):
        if self.session is not None:
            if not self.session.closed:
                await self.session.close()
            self.session = None
        self._semaphore = None
        self._interactive_semaphore = None
        self._host_semaphores.clear()

    async def _request(self, url: str, max_retries: int = 3, *, interactive: bool = False) -> tuple[int, str]:
        await self.init_session()
        semaphore = self._get_semaphore(interactive=interactive)
        host = urllib.parse.urlsplit(url).netloc
        host_semaphore = None if interactive else self._get_host_semaphore(host)

        for attempt in range(max_retries):
            retry_after: Optional[float] = None
            if host_semaphore is not None:
                async with host_semaphore:
                    async with semaphore:
                        status, text, retry_after = await self._do_get(url)
            else:
                async with semaphore:
                    status, text, retry_after = await self._do_get(url)

            if retry_after is not None:
                logger.warning(f"Rate limited (429). Retrying in {retry_after:.1f}s...")
                await asyncio.sleep(retry_after)
            else:
                return status, text

        raise Exception(f"Max retries reached for {url}")

    async def _do_get(self, url: str) -> tuple[int, str, Optional[float]]:
        async with self.session.get(url) as resp:
            status = resp.status
            if status == 429:
                raw_retry = resp.headers.get("Retry-After", "1")
                try:
                    retry_after = max(1.0, float(raw_retry))
                except (TypeError, ValueError):
                    retry_after = 1.0
                await resp.read()
                return status, "", retry_after
            text = await resp.text()
            return status, text, None

    async def get_puuid(self, region: str, game_name: str, tag_line: str, *, interactive: bool = False) -> str:
        cluster = CLUSTER_MAP.get(region.lower(), "americas")
        if cluster == "sea":
            cluster = "asia"
        safe_game_name = urllib.parse.quote(game_name, safe="")
        safe_tag_line = urllib.parse.quote(tag_line, safe="")
        url = f"https://{cluster}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/{safe_game_name}/{safe_tag_line}"

        status, text = await self._request(url, interactive=interactive)
        if status == 200:
            data = json.loads(text)
            return data["puuid"]
        raise Exception(f"Failed to get PUUID: {status} - {text}")

    async def get_account_by_puuid(self, platform: str, puuid: str) -> Optional[Dict[str, Any]]:
        # account-v1 is global across all clusters; routing to europe avoids cross-ocean RTT from our EU host
        url = f"https://europe.api.riotgames.com/riot/account/v1/accounts/by-puuid/{puuid}"
        status, text = await self._request(url)
        if status == 200:
            return json.loads(text)
        return None

    async def check_active_game(self, platform: str, puuid: str, detect_streamer: bool = True) -> Optional[Dict[str, Any]]:
        url = f"https://{platform.lower()}.api.riotgames.com/lol/spectator/v5/active-games/by-summoner/{puuid}"
        status, text = await self._request(url)

        if status == 200:
            return json.loads(text)

        if status == 404:
            if detect_streamer:
                try:
                    err = json.loads(text)
                except (ValueError, TypeError):
                    err = {}
                details = str(err.get("implementationDetails") or "").lower()
                if "spectator game info player" in details:
                    raise StreamerModeException(details)
            return None

        raise Exception(f"Failed to check active game: {status} - {text}")

    async def get_summoner_by_puuid(self, platform: str, puuid: str, *, interactive: bool = False) -> dict:
        url = f"https://{platform.lower()}.api.riotgames.com/lol/summoner/v4/summoners/by-puuid/{puuid}"
        status, text = await self._request(url, interactive=interactive)
        if status == 200:
            return json.loads(text)
        raise Exception(f"Failed to get summoner: {status} - {text}")

    async def get_recent_matches(self, platform: str, puuid: str, count: int = 5) -> list[str]:
        # Riot's match API requires the regional routing cluster (americas, europe, sea, asia)
        match_region = MATCH_REGION_MAP.get(platform.lower(), "americas")
        url = f"https://{match_region}.api.riotgames.com/lol/match/v5/matches/by-puuid/{puuid}/ids?start=0&count={count}"

        status, text = await self._request(url)
        if status == 200:
            return json.loads(text)
        raise Exception(f"Failed to get matches: {status} - {text}")

    async def get_match(self, platform: str, match_id: str) -> dict:
        match_region = MATCH_REGION_MAP.get(platform.lower(), "americas")
        url = f"https://{match_region}.api.riotgames.com/lol/match/v5/matches/{match_id}"

        status, text = await self._request(url)
        if status == 200:
            return json.loads(text)
        raise Exception(f"Failed to get match: {status} - {text}")

    async def get_rank(self, platform: str, puuid: str) -> Optional[tuple[str, int]]:
        """Fetch Ranked Solo/Duo stats for a given PUUID. Returns None on API error."""
        url = f"https://{platform.lower()}.api.riotgames.com/lol/league/v4/entries/by-puuid/{puuid}"
        try:
            status, text = await self._request(url)
            if status == 200:
                data = json.loads(text)
                for entry in data:
                    if entry.get("queueType") == "RANKED_SOLO_5x5":
                        tier = entry.get("tier", "UNRANKED").title()
                        rank = entry.get("rank", "")
                        lp = entry.get("leaguePoints", 0)
                        return f"{tier} {rank}".strip(), lp
                return "Unranked", 0
            logger.warning(f"Failed to fetch rank for {puuid}: HTTP {status}")
        except Exception as e:
            logger.warning(f"Failed to fetch rank for {puuid}: {e}")

        return None

riot_client = RiotClient()