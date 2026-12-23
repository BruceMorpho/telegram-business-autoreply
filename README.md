# Telegram Business Auto-Reply Bot (Vercel)

When a customer sends their FIRST message to your personal Telegram account (any text), the bot sends your
two saved texts from your account, in order. After that it stays silent so you can reply manually.
You manage everything with buttons in your chat with the bot.

## Panel (send /start to the bot)
- Text 1 / Text 2: tap, then send the message (formatting, links, emojis, or photo/video with caption). Forwarded messages work too.
- Preview: shows exactly what the customer gets. Remove Text 2: send only one text.
- Auto-reply On/Off.
- Repeat: Once per chat (default) / after 24h quiet / 7 days quiet / 30 days quiet.
- Notify me: the bot messages you when a new customer got the auto-reply, with what they wrote.
- Status: Business connection and recent activity.

## Setup
1. @BotFather: create the bot, then Bot Settings > turn on Business Mode (Telegram may call it Secretary Mode).
2. Vercel env vars: `BOT_TOKEN`, `ADMIN_USER_ID`, `WEBHOOK_SECRET`; connect a Neon Postgres (adds `DATABASE_URL`). Redeploy.
3. Open once in a browser: `https://<your-project>.vercel.app/api/setup?key=<WEBHOOK_SECRET>`
   It registers the webhook (no token in the URL) and returns the bot username.
4. Telegram: Settings > Business > Chat Automation > enter the bot username > allow replying > save.

Only a Business connection owned by `ADMIN_USER_ID` can trigger replies. Telegram limits: replies only in chats
with a recent incoming message; one business bot per account.
