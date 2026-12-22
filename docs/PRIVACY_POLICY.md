# Privacy Policy

**Last Updated:** December 2026

This Privacy Policy explains how FeedWatch ("we", "our", or "the Bot") collects, uses, and protects your data when you use our services within Discord.

## 1. Data We Collect
When you interact with the Bot, we collect the minimum amount of data necessary to provide our tracking services:
* **Discord Data:** Your Discord User ID, Guild (Server) IDs where you use the Bot, and your server-specific visibility preferences.
* **Riot Games Data:** When you link an account, we securely store your Riot PUUID, Game Name, Tagline, region, current rank, and statistics from your tracked matches. A saved match includes the Riot ID, PUUID, and in-game statistics of every player in it.

*Note: We do not have access to, nor do we store, your Riot Games password, email, or any sensitive login credentials.*

## 2. How We Use Your Data
The data we collect is used strictly for the functionality of the Bot:
* To fetch live game statuses and post-match statistics from the Riot Games API.
* To display your account information and match results in the servers you share with the Bot. This is on by default in every such server once you link an account, and you can turn it off per server or per account.
* To manage your per-server visibility toggles and preferences.

## 3. Data Storage and Security
All user data is stored securely in an encrypted cloud database (MongoDB Atlas). We implement industry-standard access controls to prevent unauthorized access to your data. 

## 4. Data Sharing
We **do not** sell, rent, or trade your personal data to third parties. Your data is only shared with:
* **Discord:** To display your match results via chat embeds.
* **Riot Games:** We send your encrypted PUUID/Riot ID to the official Riot Games API to fetch your match history.

## 5. Data Retention & Your Rights
Your data is retained for as long as you have a Riot account linked to the Bot. You have the right to control and delete your data at any time:
* **Immediate Deletion:** Running the `/account remove` command in Discord permanently deletes the linked Riot account, its visibility settings, and the matches saved for it. If a match was also saved for another linked player, we keep it but remove your Riot ID and PUUID from it. Removing your last account also deletes your profile and all your server settings. If a database error interrupts this, the Bot finishes it automatically. Temporary records of a game in progress expire within 3 hours. Messages already posted in Discord are not deleted.
* **Opting Out:** Tracking is on by default. To hide your data in a server without unlinking your account, run `/accounts` in that server.
* **Manual Erasure:** If you no longer have access to Discord or wish to request a full wipe of your data, you can contact us in our support server.

## 6. Policy Updates
We may update this Privacy Policy as we add new features or as API requirements change. If significant changes are made, we will notify users via the Bot's announcement channels or support server.

## 7. Contact Us
If you have questions regarding your privacy or wish to submit a data deletion request, please reach out to us in our official Support Server: https://discord.gg/ghyTQPPqEP