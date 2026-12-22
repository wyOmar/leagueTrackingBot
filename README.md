# FeedWatch

A free Discord bot that tracks your server's League of Legends games.

- **Live dashboard:** see who is in a game right now
- **Match results:** a scoreboard is posted when a ranked game ends, with LP gained or lost
- **Leaderboard:** compare everyone's rank with `/leaderboard`

### [➕ Add FeedWatch to your server](https://discord.com/oauth2/authorize?client_id=1360286328616390806)

Need help? [Join the support server](https://discord.gg/ghyTQPPqEP).

## Getting started

1. **[Add the bot](https://discord.com/oauth2/authorize?client_id=1360286328616390806)** to your server. You need the **Manage Server** permission.
2. **Run `/admin`** and click **Create Channels For Me**, or pick channels you already have.
3. **Each player runs `/account link`** with their Riot ID (like `Name#TAG`) and region. The bot asks them to change their profile icon briefly to prove they own the account. It never asks for a password.

Linked accounts are visible by default in every server the player shares with FeedWatch. Players can hide them in a server with `/accounts`.

## Commands

| Command | What it does |
| --- | --- |
| `/account link` | Link a League account |
| `/account remove` | Unlink an account and delete its saved data |
| `/accounts` | See your accounts and choose what this server can see |
| `/leaderboard` | Show the server's rank leaderboard |
| `/admin` | Choose channels and which queues get match results: Solo/Duo, Flex or Clash (needs **Manage Server**) |

## Self-hosting

You only need this if you want to run your own copy. You will need:

- [Git](https://git-scm.com/downloads) and [Docker](https://docs.docker.com/get-started/get-docker/)
- A MongoDB database. A free [MongoDB Atlas](https://www.mongodb.com/atlas) cluster works. Add your server's IP address to its access list.
- A [Riot API key](https://developer.riotgames.com/). The development key expires every 24 hours, so register a personal project for one that lasts.

### 1. Create your Discord bot

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications).
2. On the **Bot** page, copy the token and turn on **Server Members Intent**. The bot will not start without it.
3. Copy the **Application ID** from the **General Information** page. Put it in this link, then open the link to invite your bot:

```text
https://discord.com/oauth2/authorize?client_id=YOUR_APPLICATION_ID&scope=bot+applications.commands&permissions=268815376
```

### 2. Add your keys

```bash
git clone https://github.com/wyOmar/leagueTrackingBot.git
cd leagueTrackingBot
cp .env.example .env
```

Open `.env` and fill in `DISCORD_TOKEN`, `RIOT_API_KEY` and `MONGO_URI`. Leave the rest as is.

### 3. Start it

```bash
docker compose up -d --build
docker compose logs -f
```

When the logs say `Logged in as`, run `/admin` in your server. If the commands don't show up, restart Discord.

To update later:

```bash
git pull
docker compose up -d --build
```

<details>
<summary>Run it without Docker</summary>

You need Python 3.11 or newer. After filling in `.env`:

```bash
python3 -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python scripts/update_assets.py
python main.py
```

</details>

<details>
<summary>Optional: champion and rank icons in messages</summary>

Without these, the bot shows names as text. To use icons, upload them on your application's **Emojis** page in the Developer Portal. The names must match:

- **Champions:** the file names in `assets/champion/`, such as `Ahri` (run `scripts/update_assets.py` to download them)
- **Ranks:** `Iron`, `Bronze`, `Silver`, `Gold` and so on
- **Roles:** the file names in `assets/icons/`, such as `Top_icon`

</details>

## Legal

[Privacy Policy](docs/PRIVACY_POLICY.md) · [Terms of Service](docs/TERMS_OF_SERVICE.md) · [MIT License](LICENSE)

FeedWatch isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games, and all associated properties are trademarks or registered trademarks of Riot Games, Inc.
