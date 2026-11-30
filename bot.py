import os
import logging
import requests

from flask import Flask, request, jsonify

TOKEN = os.getenv("BOT_TOKEN", "")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")

API = f"https://api.telegram.org/bot{TOKEN}"

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("NOVA_GUARD")

app = Flask(__name__)


def telegram(method, data=None):
    if not TOKEN:
        return None

    try:
        response = requests.post(
            f"{API}/{method}",
            json=data or {},
            timeout=20
        )
        response.raise_for_status()
        return response.json()
    except requests.RequestException as error:
        logger.error("Telegram request failed: %s", error)
        return None


def send_message(chat_id, text):
    return telegram("sendMessage", {
        "chat_id": chat_id,
        "text": text
    })


def process_update(data):
    message = data.get("message") or data.get("edited_message")

    if not message:
        return

    chat = message.get("chat", {})
    chat_id = chat.get("id")
    text = message.get("text", "")
    members = message.get("new_chat_members", [])

    if not chat_id:
        return

    # Welcome system
    for member in members:
        if not member.get("is_bot"):
            name = member.get("first_name", "မိတ်ဆွေ")
            send_message(
                chat_id,
                f"👋 မင်္ဂလာပါ {name}!\n"
                "NOVA GUARD Group မှ ကြိုဆိုပါတယ်။ 🛡️"
            )

    if not text:
        return

    command = text.split()[0].split("@")[0].lower()

    if command == "/start":
        send_message(
            chat_id,
            "🛡️ NOVA GUARD BOT ONLINE\n\n"
            "/rules - Group စည်းကမ်းများ\n"
            "/status - Bot အခြေအနေ"
        )

    elif command == "/rules":
        send_message(
            chat_id,
            "📜 GROUP RULES\n\n"
            "1. အချင်းချင်း လေးစားပါ။\n"
            "2. Spam မလုပ်ရ။\n"
            "3. ဆဲဆိုခြင်းနှင့် နှောင့်ယှက်ခြင်း မပြုရ။\n"
            "4. Admin များ၏ စည်းမျဉ်းကို လိုက်နာပါ။"
        )

    elif command == "/status":
        send_message(chat_id, "🟢 NOVA GUARD is ONLINE.")


@app.get("/")
def home():
    return "NOVA GUARD BOT ONLINE", 200


@app.get("/health")
def health():
    return jsonify({
        "status": "online",
        "bot": "NOVA GUARD"
    })


@app.post("/telegram")
def telegram_webhook():
    if WEBHOOK_SECRET:
        supplied = request.headers.get(
            "X-Telegram-Bot-Api-Secret-Token", ""
        )
        if supplied != WEBHOOK_SECRET:
            return jsonify({"ok": False}), 403

    data = request.get_json(silent=True) or {}
    process_update(data)

    return jsonify({"ok": True})


# Register webhook when server starts
if TOKEN and BASE_URL:
    result = telegram("setWebhook", {
        "url": f"{BASE_URL}/telegram",
        "secret_token": WEBHOOK_SECRET or None,
        "allowed_updates": [
            "message",
            "edited_message",
            "my_chat_member"
        ]
    })

    if result and result.get("ok"):
        logger.info("NOVA GUARD WEBHOOK CONNECTED")
    else:
        logger.error("WEBHOOK SETUP FAILED")
else:
    logger.warning("BOT_TOKEN or RENDER_EXTERNAL_URL is missing")
