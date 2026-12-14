import aiohttp
import asyncio
import os
import json

# Define our directory paths
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
ASSETS_DIR = os.path.join(ROOT_DIR, "assets", "champion")
CHAMPION_JSON_PATH = os.path.join(ROOT_DIR, "champion.json")


async def _download_champion_icon(
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    version: str,
    champ: str,
) -> bool:
    file_path = os.path.join(ASSETS_DIR, f"{champ}.png")
    if os.path.exists(file_path):
        return False

    img_url = f"https://ddragon.leagueoflegends.com/cdn/{version}/img/champion/{champ}.png"
    last_error = None
    for attempt in range(1, 4):
        try:
            async with semaphore:
                async with session.get(img_url) as img_resp:
                    if img_resp.status == 200:
                        image_bytes = await img_resp.read()
                        tmp_path = f"{file_path}.tmp"
                        with open(tmp_path, "wb") as f:
                            f.write(image_bytes)
                        os.replace(tmp_path, file_path)
                        return True
                    last_error = f"HTTP {img_resp.status}"
        except Exception as e:
            last_error = str(e)
        if attempt < 3:
            await asyncio.sleep(attempt)

    raise RuntimeError(f"Failed to download {champ}.png after 3 attempts ({last_error})")


async def update_champions():
    os.makedirs(ASSETS_DIR, exist_ok=True)
    timeout = aiohttp.ClientTimeout(total=30)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        # 1. Fetch the latest DataDragon version
        print("Fetching latest DataDragon version...")
        async with session.get("https://ddragon.leagueoflegends.com/api/versions.json") as resp:
            resp.raise_for_status()
            versions = await resp.json()
            if not versions:
                raise RuntimeError("DataDragon versions.json returned an empty list")
            latest_version = versions[0]
            print(f"Latest patch detected: {latest_version}")

        # 2. Fetch, validate, and atomically save champion.json
        print("Fetching champion roster...")
        champ_data_url = f"https://ddragon.leagueoflegends.com/cdn/{latest_version}/data/en_US/champion.json"
        async with session.get(champ_data_url) as resp:
            resp.raise_for_status()
            champ_data_bytes = await resp.read()
            champ_data = json.loads(champ_data_bytes)
            champions = list(champ_data["data"].keys())

            tmp_json_path = f"{CHAMPION_JSON_PATH}.tmp"
            with open(tmp_json_path, "wb") as f:
                f.write(champ_data_bytes)
            os.replace(tmp_json_path, CHAMPION_JSON_PATH)
            print("Successfully saved champion.json to root directory.")

        # 3. Concurrently download missing champion icons with retries
        semaphore = asyncio.Semaphore(16)
        results = await asyncio.gather(
            *(_download_champion_icon(session, semaphore, latest_version, champ) for champ in champions)
        )
        download_count = sum(1 for downloaded in results if downloaded)
        print(f"\nUpdate complete! Downloaded {download_count} new champion assets and updated champion.json.")


if __name__ == "__main__":
    asyncio.run(update_champions())