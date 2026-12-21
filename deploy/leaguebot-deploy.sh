#!/usr/bin/env bash
# Deploys one commit of main, and goes back to the previous version if the bot
# does not start properly. See deploy/README.md.
#
# GitHub's SSH key is limited to this script, so the only input is the commit
# in SSH_ORIGINAL_COMMAND. Output ends up in public Actions logs: never print
# bot, build or git output here. Those go to $LOG_FILE on the server.
set -euo pipefail

APP_DIR="${APP_DIR:-$HOME/leagueTrackingBot}"
LOG_FILE="${LOG_FILE:-$HOME/leaguebot-deploy.log}"
READY_TIMEOUT="${READY_TIMEOUT:-120}"
SETTLE_SECONDS="${SETTLE_SECONDS:-15}"
CONTAINER=league_tracker_bot

# Keep going if GitHub disconnects, so a deploy is never left half done.
trap '' HUP PIPE

say() { echo "$*" 2>/dev/null || true; echo "$(date -u +%FT%TZ) $*" >>"$LOG_FILE"; }
die() { say "ERROR: $*"; exit 1; }
quiet() { "$@" >>"$LOG_FILE" 2>&1 </dev/null; }

start_bot() { quiet docker compose up -d --no-build --force-recreate; }

# Healthy means logged in to Discord, with every cog loaded and no restarts.
# The bot stays up when a cog fails to load, so "running" alone proves little.
is_healthy() {
  local deadline=$((SECONDS + READY_TIMEOUT)) logs
  while ((SECONDS < deadline)); do
    still_running || return 1
    logs="$(docker logs "$CONTAINER" 2>&1)" || return 1
    if [[ "$logs" == *"Failed to load extension"* ]]; then
      say "A cog failed to load."
      return 1
    fi
    if [[ "$logs" == *"Logged in as"* ]]; then
      sleep "$SETTLE_SECONDS"
      still_running
      return
    fi
    sleep 2
  done
  say "The bot did not log in within ${READY_TIMEOUT}s."
  return 1
}

still_running() {
  local state
  state="$(docker inspect -f '{{.State.Status}} {{.RestartCount}}' "$CONTAINER" 2>/dev/null)" || state=missing
  [[ "$state" == "running 0" ]] && return 0
  say "The bot stopped or restarted."
  return 1
}

main() {
  local target="${SSH_ORIGINAL_COMMAND:-${1:-}}"
  [[ "$target" =~ ^[0-9a-f]{40}$ ]] || die "Expected a full commit SHA."

  cd "$APP_DIR"
  exec 9>"$HOME/.leaguebot-deploy.lock"
  flock -n 9 || die "Another deploy is running."
  : >"$LOG_FILE"

  quiet git fetch origin main || die "Could not fetch main."
  git merge-base --is-ancestor "$target" origin/main 2>/dev/null || die "That commit is not on main."
  git diff --quiet HEAD || die "The server checkout has uncommitted changes."
  git merge-base --is-ancestor HEAD origin/main || die "The server checkout has commits that are not on main."

  # Replacing the container would kill a one-off job such as the stats backfill.
  local jobs
  jobs="$(docker top "$CONTAINER" -eo pid,args 2>/dev/null || true)"
  [[ "$jobs" != *" scripts."* ]] || die "A maintenance script is running in the bot. Try again when it finishes."

  local old_commit image old_image old_rollback
  old_commit="$(git rev-parse HEAD)"
  image="$(docker compose config --images 2>>"$LOG_FILE")" || die "Could not read the compose file."
  old_image="$(docker inspect -f '{{.Image}}' "$CONTAINER" 2>/dev/null || true)"
  old_rollback="$(docker image inspect -f '{{.Id}}' "$image:rollback" 2>/dev/null || true)"

  # Before the build: Docker can drop the live image once the build takes its tag.
  [[ -z "$old_image" ]] || quiet docker tag "$old_image" "$image:rollback" || die "Could not save the live version."

  say "Building ${target:0:7} (live: ${old_commit:0:7})"
  quiet git checkout -B main "$target" || die "Could not check out the commit."
  if ! quiet docker compose build; then
    quiet git checkout -B main "$old_commit" || say "Could not restore the checkout."
    die "Build failed. The live bot was not touched."
  fi

  say "Starting ${target:0:7}"
  if start_bot && is_healthy; then
    if [[ -n "$old_rollback" && "$old_rollback" != "$old_image" ]]; then
      quiet docker image rm "$old_rollback" || true
    fi
    say "Deployed ${target:0:7}. The bot is logged in and every cog loaded."
    return
  fi

  # Keep the evidence: recreating the container deletes its logs.
  quiet docker logs --tail 200 "$CONTAINER" || true
  [[ -n "$old_image" ]] || die "Deploy failed and there is no earlier version to go back to."

  local bad_image
  bad_image="$(docker image inspect -f '{{.Id}}' "$image:latest" 2>/dev/null || true)"
  say "Going back to ${old_commit:0:7}"
  quiet docker tag "$image:rollback" "$image:latest" || die "ROLLBACK FAILED. The bot needs attention."
  quiet git checkout -B main "$old_commit" || die "ROLLBACK FAILED. The bot needs attention."
  { start_bot && is_healthy; } || die "ROLLBACK FAILED. The bot needs attention."
  [[ -z "$bad_image" || "$bad_image" == "$old_image" ]] || quiet docker image rm "$bad_image" || true
  die "Deploy failed. ${old_commit:0:7} is live again. Details are in the log on the server."
}

main "$@"
