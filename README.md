# Telegram Business Auto-Reply Bot, Vercel version

Webhook + Postgres version of the bot, for deployment from a Git repo to Vercel.
Why a separate version: Vercel runs short-lived serverless functions, so there is no 24/7 polling process
and no persistent local SQLite file. This version receives Telegram webhooks and stores everything in Postgres.

Features: templates (text/photo/video/GIF/document/audio/voice), several messages in order
(`/use plans,choose`), keyword rules, cooldown, first-message-only window, allowlist, logs, admin commands in the bot chat.
Reply delay is max 3 s on Vercel.

## Project layout
```
index.py                FastAPI app = Vercel entrypoint (POST /api/webhook, GET / health)
tgbot/                  bot logic (autoreply, admin, db, sender, config)
scripts/set_webhook.py  one-time webhook registration (run on your computer)
requirements.txt  .env.example  .gitignore
```

## Deploy step by step

### 1. Prepare Telegram
- @BotFather: `/newbot`, copy the token. Then `/mybots` > your bot > Bot Settings > **Business Mode** > on.
- Get your numeric ID from @userinfobot.
- Make a random secret: `python -c "import secrets;print(secrets.token_urlsafe(24))"`

### 2. Import into Vercel
1. vercel.com > Add New > Project > import this repository. Framework is detected as FastAPI.
2. Before deploying, add Environment Variables: `BOT_TOKEN` (sensitive), `ADMIN_USER_ID`, `WEBHOOK_SECRET`.
3. **Database**: in the Vercel project open Storage (or Marketplace) > add **Neon Postgres** and connect it to the
   project. This adds `DATABASE_URL` automatically. Any Postgres works; just set `DATABASE_URL` yourself.
   Tables are created automatically on the first request.
4. Deploy. Open `https://<your-project>.vercel.app/`: you should see `{"ok":true,...}`.
   If you added the database after the first deploy, **redeploy**.

### 3. Register the webhook (once, from your computer)
```bash
export BOT_TOKEN=... ADMIN_USER_ID=... WEBHOOK_SECRET=...      # or put them in a local .env
python scripts/set_webhook.py https://<your-project>.vercel.app
```
Use your production domain (`<project>.vercel.app`). If Telegram reports 401/403, check Vercel Deployment Protection.

### 4. Use it
1. Open your bot in Telegram, press **Start**.
2. `/new plans` > forward your promo message. `/new choose` > send "Choose plan" (optional).
3. `/preview plans`, then `/use plans` (or `/use plans,choose`), `/mode all`, `/firstonly 8760`, `/on`.
4. Telegram app > Settings > Telegram Business > Chat Automation > enter the bot username >
   keep **Reply to messages** allowed > save. The bot confirms "Business connection active".
5. Test from another account. `/status` and `/logs` show what happened.

## Things to know
- Cold starts: the first message after idle can take a few seconds. Replies still arrive.
- Don't run a polling version with the same token while the webhook is set (use `deleteWebhook` to go back).
- Vercel's free Hobby plan is for personal, non-commercial use. If you sell subscriptions, check Vercel's terms or use a VPS.
- Webhook calls without the right `X-Telegram-Bot-Api-Secret-Token` get 403. Only `ADMIN_USER_ID` can use admin
  commands; only a Business connection owned by that account triggers replies.
- Telegram limits: replies only to chats with an incoming message in the last 24 h; one business bot per account.

## Troubleshooting
| Problem | Fix |
|---|---|
| Deploy fails: no entrypoint | Keep `index.py` and `requirements.txt` in the repo root. |
| 500, logs say "Missing environment variable" | Add the variable in Vercel settings, then redeploy. |
| DB connection/SSL errors | Use the Neon pooled `DATABASE_URL` with `sslmode=require`. |
| Bot silent, `getWebhookInfo` has `last_error_message` | 403 = wrong `WEBHOOK_SECRET`; 401 = Vercel protection; 500 = check Vercel Logs. |
| Bot silent, no webhook errors | Business connection missing or "Reply to messages" off; use `/status` and `/logs`. |
| No second reply to same chat | Cooldown/first-only is working. Use `/cooldown 0` and `/firstonly 0` while testing. |
