import os
import re
import ipaddress
import time
import logging
import threading
import requests

from collections import defaultdict, deque
from urllib.parse import urlparse
from flask import Flask, request, jsonify

TOKEN = os.getenv("BOT_TOKEN", "")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
BASE_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")

API = f"https://api.telegram.org/bot{TOKEN}"

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("NOVA_GUARD")

app = Flask(__name__)

# Anti-Spam Settings
FLOOD_LIMIT = 6
FLOOD_WINDOW = 8
REPEAT_LIMIT = 3
REPEAT_WINDOW = 15

message_history = defaultdict(deque)
admin_cache = {}
history_lock = threading.Lock()


def telegram(method, data=None):
    if not TOKEN:
        logger.error("BOT_TOKEN is missing")
        return None

    try:
        response = requests.post(
            f"{API}/{method}",
            json=data or {},
            timeout=20
        )

        try:
            result = response.json()
        except ValueError:
            result = {"ok": False, "description": response.text[:500]}

        if not response.ok or not result.get("ok"):
            logger.error(
                "TELEGRAM API ERROR method=%s http=%s result=%s",
                method, response.status_code, result
            )

        return result

    except requests.RequestException:
        logger.exception("Telegram request failed: method=%s", method)
        return None


def send_message(chat_id, text):
    return telegram("sendMessage", {
        "chat_id": chat_id,
        "text": text
    })


def is_group(chat):
    return chat.get("type") in ("group", "supergroup")


def is_admin(chat_id, user_id):
    key = (chat_id, user_id)
    now = time.monotonic()

    cached = admin_cache.get(key)

    if cached and cached["expires"] > now:
        return cached["admin"]

    result = telegram("getChatMember", {
        "chat_id": chat_id,
        "user_id": user_id
    })

    # Fail safely if Telegram cannot verify membership.
    if not result or not result.get("ok"):
        return True

    status = result.get("result", {}).get("status")

    admin = status in ("creator", "administrator")

    admin_cache[key] = {
        "admin": admin,
        "expires": now + 60
    }

    return admin


def is_spam(chat_id, user_id, text):
    now = time.monotonic()
    key = (chat_id, user_id)

    normalized = " ".join(text.lower().split())

    if not normalized:
        return False

    with history_lock:
        history = message_history[key]

        # Remove old messages
        while history and now - history[0][0] > REPEAT_WINDOW:
            history.popleft()

        history.append((now, normalized))

        recent = [
            item for item in history
            if now - item[0] <= FLOOD_WINDOW
        ]

        repeats = sum(
            1 for _, old_text in history
            if old_text == normalized
        )

        flood = len(recent) > FLOOD_LIMIT
        repeated = repeats >= REPEAT_LIMIT

        if flood or repeated:
            history.clear()
            logger.warning(
                "SPAM DETECTED: chat=%s user=%s",
                chat_id,
                user_id
            )
            return True

    return False


def delete_spam(chat_id, message_id):
    logger.info(
        "DELETE ATTEMPT chat=%s message=%s",
        chat_id, message_id
    )

    result = telegram("deleteMessage", {
        "chat_id": chat_id,
        "message_id": message_id
    })

    if result and result.get("ok"):
        logger.info("SPAM MESSAGE DELETED chat=%s", chat_id)
        return True

    logger.warning(
        "SPAM DELETE FAILED chat=%s message=%s result=%s",
        chat_id, message_id, result
    )
    return False


def restrict_spammer(chat_id, user_id):
    # Telegram restriction: 60 seconds
    permissions = {
        "can_send_messages": False,
        "can_send_audios": False,
        "can_send_documents": False,
        "can_send_photos": False,
        "can_send_videos": False,
        "can_send_video_notes": False,
        "can_send_voice_notes": False,
        "can_send_polls": False,
        "can_send_other_messages": False,
        "can_add_web_page_previews": False
    }

    result = telegram("restrictChatMember", {
        "chat_id": chat_id,
        "user_id": user_id,
        "permissions": permissions,
        "until_date": int(time.time()) + 60
    })

    if result and result.get("ok"):
        logger.warning(
            "SPAMMER RESTRICTED chat=%s user=%s duration=60s",
            chat_id, user_id
        )
        return True

    logger.error(
        "SPAM RESTRICTION FAILED chat=%s user=%s result=%s",
        chat_id, user_id, result
    )
    return False




# NOVA GUARD V1.3 - Smart Link Protection
URL_PATTERN = re.compile(
    r"""(?i)(?:https?://|www\.)[^\s<>"']+"""
    r"""|(?<![@\w])(?:[a-z0-9-]+\.)+"""
    r"""(?:com|net|org|info|biz|xyz|top|site|online|store|app|io|me|co|gg|ru|cn|tk|ml|ga|cf|gq|pw|cc|tv|dev|edu|gov|mm|asia)"""
    r"""(?:/[^\s<>"']*)?"""
)

SHORTENER_DOMAINS = {
    "bit.ly", "tinyurl.com", "t.co", "cutt.ly",
    "rb.gy", "is.gd", "rebrand.ly", "tiny.cc",
    "shorturl.at", "ow.ly", "buff.ly"
}

TRUSTED_DOMAINS = {
    "facebook.com", "fb.watch", "youtube.com", "youtu.be",
    "tiktok.com", "vm.tiktok.com", "vt.tiktok.com",
    "instagram.com", "x.com", "twitter.com",
    "telegram.org", "t.me", "google.com", "googleusercontent.com",
    "microsoft.com", "apple.com", "github.com", "wikipedia.org"
}

SCAM_TERMS = (
    "claim your prize", "claim now", "free gift", "you are winner",
    "you won", "giveaway", "airdrop", "guaranteed profit",
    "double your money", "verify your account", "confirm your password",
    "အခမဲ့ဆု", "ဆုလက်ဆောင်", "ဆုရရှိ", "ဆုငွေ",
    "အမြတ်အာမခံ", "အကောင့်အတည်ပြု", "မဲပေါက်",
    "ငွေထုတ်ယူရန်", "အခမဲ့လက်ဆောင်"
)


def has_suspicious_link(message, text):
    links = URL_PATTERN.findall(text or "")

    # Also inspect hidden clickable links in Telegram messages.
    entities = message.get("entities", []) + message.get("caption_entities", [])
    for entity in entities:
        if entity.get("type") == "text_link" and entity.get("url"):
            links.append(entity["url"])

    if not links:
        return False

    lowered = (text or "").lower()
    scam_text = any(term in lowered for term in SCAM_TERMS)

    for raw_url in links:
        raw_url = raw_url.rstrip(".,!?;:)]}")
        candidate = raw_url if "://" in raw_url else "https://" + raw_url

        try:
            parsed = urlparse(candidate)
            host = (parsed.hostname or "").lower().strip(".")
        except ValueError:
            logger.warning("SUSPICIOUS LINK: invalid URL format")
            return True

        if not host:
            continue

        # IP-address links and punycode domains can disguise destinations.
        try:
            ipaddress.ip_address(host)
            logger.warning("SUSPICIOUS LINK: IP address URL detected")
            return True
        except ValueError:
            pass

        if "xn--" in host:
            logger.warning("SUSPICIOUS LINK: punycode domain detected")
            return True

        trusted = any(
            host == domain or host.endswith("." + domain)
            for domain in TRUSTED_DOMAINS
        )

        shortened = host in SHORTENER_DOMAINS

        # Shortened or unknown domains are flagged when paired with scam wording.
        if scam_text and not trusted:
            logger.warning("SUSPICIOUS LINK: scam wording with untrusted domain")
            return True

        if shortened and scam_text:
            logger.warning("SUSPICIOUS LINK: shortened scam URL")
            return True

    return False


def delete_link_message(chat_id, message_id):
    logger.info(
        "LINK DELETE ATTEMPT chat=%s message=%s",
        chat_id, message_id
    )

    result = telegram("deleteMessage", {
        "chat_id": chat_id,
        "message_id": message_id
    })

    if result and result.get("ok"):
        logger.warning("SUSPICIOUS LINK DELETED chat=%s", chat_id)
        return True

    logger.error(
        "LINK DELETE FAILED chat=%s message=%s result=%s",
        chat_id, message_id, result
    )
    return False


def process_update(data):
    message = data.get("message") or data.get("edited_message")

    if not message:
        return

    # NOVA GUARD V1.4 Advertisement System
    from ads_system import handle_update
    if handle_update(message, TOKEN, is_admin):
        return

    chat = message.get("chat", {})
    chat_id = chat.get("id")
    message_id = message.get("message_id")
    sender = message.get("from", {})

    text = message.get("text") or message.get("caption", "")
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

    # Anti-Spam protection for groups
    if is_group(chat) and sender.get("id"):
        logger.info(
            "GROUP MESSAGE RECEIVED chat=%s user=%s",
            chat_id, sender.get("id")
        )

        # Ignore bots and anonymous admin messages
        if sender.get("is_bot") or message.get("sender_chat"):
            pass

        elif not command.startswith("/"):
            user_id = sender["id"]

            # Group admins are exempt
            admin = is_admin(chat_id, user_id)
            logger.info(
                "ADMIN CHECK chat=%s user=%s admin=%s",
                chat_id, user_id, admin
            )

            if not admin:
                if has_suspicious_link(message, text):
                    if message_id:
                        delete_link_message(chat_id, message_id)
                    return

                if is_spam(chat_id, user_id, text):
                    if message_id:
                        delete_spam(chat_id, message_id)

                    restrict_spammer(chat_id, user_id)
                    return

    # Bot commands
    if command == "/start":
        send_message(
            chat_id,
            "🛡️ NOVA GUARD BOT ONLINE\n\n"
            "/rules - Group စည်းကမ်းများ\n"
            "/status - Bot အခြေအနေ\n"
            "/antispam - Anti-Spam အခြေအနေ"
        )

    elif command == "/rules":
        send_message(
            chat_id,
            "📜 NOVA GUARD GROUP RULES\n\n"
            "1. အချင်းချင်း လေးစားပါ။\n"
            "2. Spam မလုပ်ရ။\n"
            "3. ထပ်ခါထပ်ခါ စာမပို့ရ။\n"
            "4. ခွင့်မပြုထားသော Link များ မပို့ရ။\n"
            "5. Admin များ၏ စည်းမျဉ်းကို လိုက်နာပါ။\n\n"
            "🛡️ NOVA GUARD PROTECTION"
        )

    elif command == "/status":
        send_message(
            chat_id,
            "🟢 NOVA GUARD is ONLINE.\n"
            "🛡️ Anti-Spam System: ACTIVE"
        )

    elif command == "/antispam":
        send_message(
            chat_id,
            "🛡️ ANTI-SPAM STATUS\n\n"
            "Status: ACTIVE\n"
            "Flood Detection: ON\n"
            "Repeated Message Detection: ON\n"
            "Admin Exemption: ON"
        )


@app.get("/")
def home():
    return "NOVA GUARD BOT ONLINE", 200


@app.get("/health")
def health():
    return jsonify({
        "status": "online",
        "bot": "NOVA GUARD",
        "antispam": "active"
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

    try:
        process_update(data)
    except Exception:
        logger.exception("UPDATE PROCESSING ERROR")

    return jsonify({"ok": True})


# Register Telegram webhook
if TOKEN and BASE_URL:
    webhook_data = {
        "url": f"{BASE_URL}/telegram",
        "allowed_updates": [
            "message",
            "edited_message",
            "my_chat_member"
        ]
    }

    if WEBHOOK_SECRET:
        webhook_data["secret_token"] = WEBHOOK_SECRET

    result = telegram("setWebhook", webhook_data)

    if result and result.get("ok"):
        logger.info("NOVA GUARD WEBHOOK CONNECTED")
    else:
        logger.error("WEBHOOK SETUP FAILED")
else:
    logger.warning(
        "BOT_TOKEN or RENDER_EXTERNAL_URL is missing"
    )
