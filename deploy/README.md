# Deploys

Merging to `main` deploys the bot. The workflow checks that the code compiles, joins the tailnet, and asks the server to deploy that commit.

On the server, `leaguebot-deploy.sh` builds the new version while the old one keeps running, then swaps them. If the bot does not log in to Discord, a cog fails to load, or it restarts, the previous version goes back live and the run fails.

- **Redeploy:** Actions → Deploy Bot to vps → Run workflow.
- **Go back to an older version:** re-run that version's deploy from the Actions list.
- **See why a deploy failed:** `~deploy-bot/leaguebot-deploy.log` on the server. Actions logs are public, so they only show the outcome.

`LOG_LEVEL` must stay at `INFO` or `DEBUG`, because the health check looks for the login message.

## Server setup

The script runs from a root-owned copy, so a merge cannot change it. Reinstall it after editing it here:

```bash
sudo install -m 755 deploy/leaguebot-deploy.sh /usr/local/bin/leaguebot-deploy
```

GitHub's key can only run that script. In `~deploy-bot/.ssh/authorized_keys`:

```
restrict,command="/usr/local/bin/leaguebot-deploy" ssh-ed25519 AAAA... github-actions-deploy
```

Tailscale SSH answers port 22 on the tailnet and ignores `authorized_keys`, so the workflow uses port 2222, which passes through to the normal SSH server:

```bash
tailscale serve --bg --tcp 2222 tcp://localhost:22
```

The tailnet policy should let `tag:ci` reach that port on the server and nothing else.

## GitHub secrets

| Secret | Value |
|---|---|
| `TS_OAUTH_CLIENT_ID`, `TS_AUDIENCE` | Tailscale federated identity, limited to this repository's `main` branch, with the `auth_keys` scope and `tag:ci` |
| `DEPLOY_HOST` | The server's Tailscale address |
| `DEPLOY_HOST_KEY` | The server's SSH host key, as `ssh-ed25519 AAAA...` |
| `DEPLOY_SSH_KEY` | Private half of the key above |
