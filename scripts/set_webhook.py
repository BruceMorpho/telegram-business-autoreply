"""Run ONCE from your computer after deploying (and again if you change WEBHOOK_SECRET or the URL).

    python scripts/set_webhook.py https://your-project.vercel.app

Reads BOT_TOKEN, ADMIN_USER_ID, WEBHOOK_SECRET from the environment or a local .env file.
"""
import json
import os
import sys
import urllib.request

ALLOWED = ["message", "business_connection", "business_message",
           "edited_business_message", "deleted_business_messages"]


def load_env():
    if os.path.exists(".env"):
        for line in open(".env", encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def call(token, method, payload):
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}",
                                 data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def main():
    if len(sys.argv) != 2 or not sys.argv[1].startswith("https://"):
        sys.exit("Usage: python scripts/set_webhook.py https://your-project.vercel.app")
    load_env()
    token, admin_id, secret = (os.getenv(k) for k in ("BOT_TOKEN", "ADMIN_USER_ID", "WEBHOOK_SECRET"))
    if not (token and admin_id and secret):
        sys.exit("Set BOT_TOKEN, ADMIN_USER_ID and WEBHOOK_SECRET (env or .env)")
    url = sys.argv[1].rstrip("/") + "/api/webhook"
    print("setWebhook:", call(token, "setWebhook", {"url": url, "secret_token": secret,
                                                    "allowed_updates": ALLOWED}))
    cmds = [("new", "Create or replace a template"), ("templates", "List templates"),
            ("preview", "Preview a template"), ("use", "Set active template(s)"),
            ("on", "Enable auto-reply"), ("off", "Disable auto-reply"), ("status", "Show settings"),
            ("logs", "Delivery and error log"), ("help", "All commands")]
    print("setMyCommands:", call(token, "setMyCommands", {
        "commands": [{"command": c, "description": d} for c, d in cmds],
        "scope": {"type": "chat", "chat_id": int(admin_id)}}))
    info = call(token, "getWebhookInfo", {})["result"]
    print("webhook info:", {k: info.get(k) for k in ("url", "pending_update_count", "last_error_message")})


if __name__ == "__main__":
    main()
