# FeedWatch

A free Discord bot that tracks your server's League of Legends games.

- **Live dashboard:** see who is in a game right now
- **Match results:** results are posted when a ranked game ends, with LP changes for Solo/Duo
- **Leaderboard:** compare everyone's Solo/Duo rank with `/leaderboard`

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
| `/leaderboard` | Show the server's Solo/Duo leaderboard |
| `/admin` | Choose channels and which queues get match results: Solo/Duo, Flex or Clash (needs **Manage Server**) |

## Self-hosting

You only need this if you want to run your own copy. You will need:

- [Git](https://git-scm.com/downloads) and [Docker](https://docs.docker.com/get-started/get-docker/), or Python 3.11+ if you [don't want Docker](#run-it-without-docker)
- A MongoDB database. A free [MongoDB Atlas](https://www.mongodb.com/atlas) cluster works. Add the public IP address of the computer running the bot to its **Network Access** list.
- A [Riot API key](https://developer.riotgames.com/). The development key expires every 24 hours, so only use it for testing. For a lasting key, register a personal project (small private servers) or a production one (public bots). Do this before players link accounts, because accounts linked with one project's key don't work with another's.

### 1. Create your Discord bot

1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications).
2. On the **Bot** page, click **Reset Token** and copy the token. Then turn on **Server Members Intent** and save. The bot will not start without it.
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

For Atlas, `MONGO_URI` is the connection string shown under **Connect → Drivers**. Replace `<db_password>` with your database user's password. A password with only letters and numbers avoids formatting problems.

### 3. Start it

```bash
docker compose up -d --build
docker compose logs -f
```

When the logs say `Logged in as`, press `Ctrl+C` to close them (the bot keeps running) and run `/admin` in your server. If the commands don't show up, restart Discord.

If the logs keep repeating an error, check the values in `.env`, the **Server Members Intent** and, for Atlas, the **Network Access** list.

After any change to `.env`, run `docker compose up -d` again. If `/account link` can't find a Riot ID you know is right, your Riot key has probably expired. Put a new one in `.env` and run that command.

To update later:

```bash
git pull
docker compose up -d --build
```

### Run it without Docker

With Python 3.11 or newer, do steps 1 and 2, then:

```bash
python3 -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python scripts/update_assets.py
python main.py
```

<details>
<summary>Optional: champion and rank icons in messages</summary>

Without these, the bot shows champions and ranks as text. To use icons, upload them on your application's **Emojis** page in the Developer Portal, then restart the bot (`docker compose restart`). The names must match:

- **Champions:** the champion file names, such as `Ahri`. With Docker, copy the images out with `docker compose cp league-bot:/app/assets/champion ./champion-icons`. Without Docker, they are in `assets/champion/`.
- **Ranks:** `Iron`, `Bronze`, `Silver`, `Gold`, `Platinum`, `Emerald`, `Diamond`, `Master`, `Grandmaster`, `Challenger`. You need to supply these images.
- **Roles:** the file names in `assets/icons/`, such as `Top_icon`

</details>

## Legal

[Privacy Policy](docs/PRIVACY_POLICY.md) · [Terms of Service](docs/TERMS_OF_SERVICE.md) · [MIT License](LICENSE)

FeedWatch isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games, and all associated properties are trademarks or registered trademarks of Riot Games, Inc.
