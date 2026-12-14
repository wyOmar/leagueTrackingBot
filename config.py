from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    DISCORD_TOKEN: str
    RIOT_API_KEY: str
    MONGO_URI: str
    MONGO_DB_NAME: str = "league_tracker"
    LOG_LEVEL: str = "INFO"

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

settings = Settings()

# Static Mappings Expanded
PLATFORM_MAP = {
    "na": "na1", "euw": "euw1", "eune": "eun1", "kr": "kr", "oce": "oc1",
    "jp": "jp1", "br": "br1", "las": "la2", "lan": "la1", "tr": "tr1",
    "ru": "ru", "ph": "ph2", "sg": "sg2", "th": "th2", "tw": "tw2", "vn": "vn2", "me": "me1"
}

CLUSTER_MAP = {
    "na": "americas", "br": "americas", "las": "americas", "lan": "americas",
    "euw": "europe", "eune": "europe", "tr": "europe", "ru": "europe", "me": "europe",
    "kr": "asia", "jp": "asia",
    "oce": "sea", "ph": "sea", "sg": "sea", "th": "sea", "tw": "sea", "vn": "sea"
}

MATCH_REGION_MAP = {
    "na1": "americas", "br1": "americas", "la1": "americas", "la2": "americas",
    "euw1": "europe", "eun1": "europe", "tr1": "europe", "ru": "europe", "me1": "europe",
    "kr": "asia", "jp1": "asia",
    "oc1": "sea", "ph2": "sea", "sg2": "sea", "th2": "sea", "tw2": "sea", "vn2": "sea"
}

QUEUE_ID_MAP = {
    # Custom Games
    0: "Custom Game",
    3100: "Custom (Blind Pick)",
    3110: "Custom (Draft Pick)",
    3120: "Custom (All Random)",
    3130: "Custom (Tournament Draft)",
    3140: "Multiplayer Practice Tool",
    3200: "ARAM Custom (Blind Pick)",
    3210: "ARAM Custom (Draft Pick)",
    3220: "ARAM Custom (All Random)",
    3230: "ARAM Custom (Tournament Draft)",
    3240: "ARAM Mayhem Custom",
    3250: "Howling Abyss Custom (First Blood)",
    3260: "Classic Rift Custom (Blind Pick)",
    3262: "Classic Rift Custom (Draft Pick)",
    3270: "ARAM Mayhem Custom",
    3280: "ARAM Mayhem Classic-ish Custom",

    # Summoner's Rift Standard & Ranked
    400: "Draft Pick",
    420: "Ranked Solo/Duo",
    430: "Blind Pick",
    440: "Ranked Flex",
    480: "Swiftplay",
    490: "Quickplay",

    # ARAM & Variants
    450: "ARAM",
    2400: "ARAM Mayhem",
    2410: "ARAM Mayhem Tournament",
    2450: "ARAM Mayhem Classic-ish",

    # Clash
    700: "Clash",
    720: "ARAM Clash",
    740: "ARURF Clash",

    # Co-op vs. AI & Tutorials
    830: "Co-op vs. AI (Intro)",
    840: "Co-op vs. AI (Beginner)",
    850: "Co-op vs. AI (Intermediate)",
    860: "ARAM Co-op vs. AI",
    870: "Co-op vs. AI (Intro)",
    880: "Co-op vs. AI (Beginner)",
    890: "Co-op vs. AI (Intermediate)",
    2000: "Tutorial (Part 1)",
    2010: "Tutorial (Part 2)",
    2020: "Tutorial (Part 3)",

    # Rotating & Special Game Modes
    900: "ARURF",
    920: "Legend of the Poro King",
    950: "Doom Bots",
    960: "Doom Bots",
    1010: "Snow ARURF",
    1020: "One For All",
    1300: "Nexus Blitz",
    1400: "Ultimate Spellbook",
    1700: "Arena",
    1710: "Arena",
    1740: "Bravery Arena",
    1750: "Arena 3x6",
    1810: "Swarm",
    1820: "Swarm",
    1830: "Swarm",
    1840: "Swarm",
    1900: "URF",
    2300: "Brawl",
    4200: "Doom Bots",
    4210: "Doom Bots",
    4220: "Doom Bots (Hard)",
    4240: "Doom Bots (Veigar's Curse)",
    4250: "Doom Bots (Veigar's Evil)",
    4260: "Doom Bots (Veigar's Doom)",
    4300: "Classic Rift",
    4310: "Classic Rift",
    4320: "Classic Rift (Co-op vs. AI)",

    # Teamfight Tactics
    1090: "TFT Normal",
    1100: "TFT Ranked",
    1110: "TFT Tutorial",
    1130: "TFT Hyper Roll",
    1150: "TFT Double Up",
    1160: "TFT Double Up",
    1210: "TFT Choncc's Treasure",
    1220: "TFT Tocker's Trials",
    1230: "TFT Choncc's Treasure",
    3000: "TFT Custom",
    3010: "TFT Hyper Roll Custom",
    3020: "TFT Double Up Custom",
}

QUEUE_SOLO = 420