import os

# Real environment variables win over .env, so tests can never reach the live bot or its database.
os.environ["DISCORD_TOKEN"] = "test"
os.environ["RIOT_API_KEY"] = "test"
os.environ["MONGO_URI"] = os.environ.get("TEST_MONGO_URI", "mongodb://localhost:1")
os.environ["MONGO_DB_NAME"] = "feedwatch_test"
