import os
import time
import logging
import threading
import requests

from urllib.parse import urlparse

logger = logging.getLogger("NOVA_GUARD_ADS")

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_SECRET_KEY = os.getenv("SUPABASE_SECRET_KEY", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or "0")

pending_ads = {}
pending_lock = threading.Lock()

def db_request(method, table, params=None, payload=None, prefer=None):
    if not SUPABASE_URL or not SUPABASE_SECRET_KEY:
        logger.error("SUPABASE CONFIGURATION MISSING")
        return None

    headers = {
        "apikey": SUPABASE_SECRET_KEY,
        "Authorization": f"Bearer {SUPABASE_SECRET_KEY}",
        "Content-Type": "application/json"
    }

    if prefer:
        headers["Prefer"] = prefer

    try:
        response = requests.request(
            method,
            f"{SUPABASE_URL}/rest/v1/{table}",
            headers=headers,
            params=params,
            json=payload,
            timeout=20
        )

        if not response.ok:
            logger.error(
                "SUPABASE ERROR table=%s status=%s",
                table, response.status_code
            )
            return None

        if response.status_code == 204 or not response.text:
            return []

        return response.json()

    except requests.RequestException:
        logger.exception("SUPABASE CONNECTION FAILED")
        return None


def save_user(user_id, consent):
    return db_request(
        "POST",
        "ad_users",
        params={"on_conflict": "telegram_user_id"},
        payload={
            "telegram_user_id": user_id,
            "consent": consent
        },
        prefer="resolution=merge-duplicates,return=minimal"
    ) is not None


def save_group(chat_id, title, enabled):
    return db_request(
        "POST",
        "ad_groups",
        params={"on_conflict": "chat_id"},
        payload={
            "chat_id": chat_id,
            "title": title or "Telegram Group",
            "enabled": enabled
        },
        prefer="resolution=merge-duplicates,return=minimal"
    ) is not None


def valid_button_url(url):
    try:
        parsed = urlparse(url)
        return (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
        )
    except ValueError:
        return False


def send_telegram(token, method, payload):
    if not token:
        return False

    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/{method}",
            json=payload,
            timeout=20
        )
        result = response.json()
        return response.ok and result.get("ok", False)
    except (requests.RequestException, ValueError):
        logger.exception("ADVERTISEMENT DELIVERY FAILED")
        return False


def log_delivery(ad_id, target_type, target_id, status, error=None):
    db_request(
        "POST",
        "ad_delivery_logs",
        payload={
            "ad_id": ad_id,
            "target_type": target_type,
            "target_id": target_id,
            "delivery_status": status,
            "error_message": error
        },
        prefer="return=minimal"
    )


def deliver_one(token, ad, target_id, target_type):
    button = {
        "inline_keyboard": [[
            {
                "text": ad.get("button_label") or "🚀 JOIN CHANNEL 💎",
                "url": ad["button_url"]
            }
        ]]
    }

    if ad.get("photo_file_id"):
        method = "sendPhoto"
        payload = {
            "chat_id": target_id,
            "photo": ad["photo_file_id"],
            "caption": ad["body"],
            "reply_markup": button
        }
    else:
        method = "sendMessage"
        payload = {
            "chat_id": target_id,
            "text": ad["body"],
            "reply_markup": button
        }

    success = send_telegram(token, method, payload)

    if success:
        log_delivery(ad["id"], target_type, target_id, "sent")
    else:
        log_delivery(
            ad["id"], target_type, target_id,
            "failed", "Telegram delivery failed"
        )

    return success


def broadcast_ad(ad_id):
    token = os.getenv("BOT_TOKEN", "")

    ads = db_request(
        "GET",
        "advertisements",
        params={"id": f"eq.{ad_id}", "select": "*", "limit": "1"}
    )

    if not ads:
        logger.error("ADVERTISEMENT NOT FOUND id=%s", ad_id)
        return

    ad = ads[0]

    if ad.get("status") != "active":
        return

    users = db_request(
        "GET",
        "ad_users",
        params={
            "select": "telegram_user_id",
            "consent": "eq.true",
            "limit": "1000"
        }
    ) or []

    groups = db_request(
        "GET",
        "ad_groups",
        params={
            "select": "chat_id",
            "enabled": "eq.true",
            "limit": "1000"
        }
    ) or []

    sent = 0
    failed = 0

    for item in users:
        target_id = item["telegram_user_id"]
        if deliver_one(token, ad, target_id, "user"):
            sent += 1
        else:
            failed += 1
        time.sleep(0.2)

    for item in groups:
        target_id = item["chat_id"]
        if deliver_one(token, ad, target_id, "group"):
            sent += 1
        else:
            failed += 1
        time.sleep(0.2)

    logger.info(
        "ADVERTISEMENT FINISHED id=%s sent=%s failed=%s",
        ad_id, sent, failed
    )

    db_request(
        "PATCH",
        "advertisements",
        params={"id": f"eq.{ad_id}"},
        payload={"status": "completed"},
        prefer="return=minimal"
    )


def create_ad(token, chat_id, message):
    text = message.get("text") or message.get("caption") or ""
    photo = message.get("photo") or []
    photo_id = photo[-1]["file_id"] if photo else None

    if not text.strip():
        send_telegram(token, "sendMessage", {
            "chat_id": chat_id,
            "text": "ကြော်ငြာစာသား သို့မဟုတ် Photo Caption ထည့်ပေးပါ။"
        })
        return

    url = pending_ads.get(ADMIN_ID)

    if not url:
        return

    title = text.strip().splitlines()[0][:100]

    result = db_request(
        "POST",
        "advertisements",
        payload={
            "title": title,
            "body": text.strip(),
            "photo_file_id": photo_id,
            "button_label": "🚀 JOIN CHANNEL 💎",
            "button_url": url,
            "status": "active",
            "created_by": ADMIN_ID
        },
        prefer="return=representation"
    )

    with pending_lock:
        pending_ads.pop(ADMIN_ID, None)

    if not result:
        send_telegram(token, "sendMessage", {
            "chat_id": chat_id,
            "text": "❌ ကြော်ငြာသိမ်းဆည်းမှု မအောင်မြင်ပါ။ Logs ကို စစ်ဆေးပါ။"
        })
        return

    ad_id = result[0]["id"]

    send_telegram(token, "sendMessage", {
        "chat_id": chat_id,
        "text": (
            f"✅ ကြော်ငြာ #{ad_id} သိမ်းပြီးပါပြီ။\n"
            "ခွင့်ပြုထားသော User နှင့် Group များသို့ ပို့နေပါပြီ။"
        )
    })

    threading.Thread(
        target=broadcast_ad,
        args=(ad_id,),
        daemon=True
    ).start()


def handle_update(message, token, is_admin_func):
    chat = message.get("chat", {})
    chat_id = chat.get("id")
    chat_type = chat.get("type")
    sender = message.get("from", {})
    user_id = sender.get("id")
    text = message.get("text") or message.get("caption") or ""

    if not chat_id or not user_id:
        return False

    command = text.split()[0].split("@")[0].lower() if text else ""

    if chat_type == "private" and command == "/start":
        save_user(user_id, False)
        send_telegram(token, "sendMessage", {
            "chat_id": chat_id,
            "text": (
                "🛡️ NOVA GUARD မှ ကြိုဆိုပါတယ်။\n\n"
                "ကြော်ငြာများကို လက်ခံလိုပါက /ads_on ကိုနှိပ်ပါ။\n"
                "ပိတ်လိုပါက /ads_off ကိုနှိပ်ပါ။"
            )
        })
        return True

    if chat_type == "private" and command == "/ads_on":
        ok = save_user(user_id, True)
        send_telegram(token, "sendMessage", {
            "chat_id": chat_id,
            "text": "✅ ကြော်ငြာလက်ခံမှု ဖွင့်ပြီးပါပြီ။"
            if ok else "❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။"
        })
        return True

    if chat_type == "private" and command == "/ads_off":
        ok = save_user(user_id, False)
        send_telegram(token, "sendMessage", {
            "chat_id": chat_id,
            "text": "🔕 ကြော်ငြာလက်ခံမှု ပိတ်ပြီးပါပြီ။"
            if ok else "❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။"
        })
        return True

    if chat_type in ("group", "supergroup"):
        if command in ("/ads_enable", "/ads_disable"):
            if not is_admin_func(chat_id, user_id):
                send_telegram(token, "sendMessage", {
                    "chat_id": chat_id,
                    "text": "ဒီလုပ်ဆောင်ချက်ကို Group Admin များသာ လုပ်နိုင်ပါတယ်။"
                })
                return True

            enabled = command == "/ads_enable"
            ok = save_group(chat_id, chat.get("title"), enabled)

            send_telegram(token, "sendMessage", {
                "chat_id": chat_id,
                "text": (
                    "✅ ဒီ Group အတွက် ကြော်ငြာလက်ခံမှု ဖွင့်ပြီးပါပြီ။"
                    if enabled else
                    "🔕 ဒီ Group အတွက် ကြော်ငြာလက်ခံမှု ပိတ်ပြီးပါပြီ။"
                ) if ok else "❌ Database ချိတ်ဆက်မှု မအောင်မြင်ပါ။"
            })
            return True

    if chat_type == "private" and user_id == ADMIN_ID:
        if command == "/newad":
            parts = text.split(maxsplit=1)
            url = parts[1].strip() if len(parts) > 1 else ""

            if not valid_button_url(url):
                send_telegram(token, "sendMessage", {
                    "chat_id": chat_id,
                    "text": "အသုံးပြုပုံ:\n/newad https://t.me/yourchannel"
                })
                return True

            with pending_lock:
                pending_ads[ADMIN_ID] = url

            send_telegram(token, "sendMessage", {
                "chat_id": chat_id,
                "text": (
                    "📝 အခု ကြော်ငြာစာသားကို ပို့ပါ။\n"
                    "Photo ကြော်ငြာဆို Caption ပါတဲ့ Photo ပို့နိုင်ပါတယ်။\n"
                    "ပို့လိုက်တာနဲ့ လက်ခံခွင့်ပြုထားသူများထံ ပို့ပါမယ်။"
                )
            })
            return True

        if user_id in pending_ads and text:
            create_ad(token, chat_id, message)
            return True

        if command == "/adstats":
            users = db_request(
                "GET", "ad_users",
                params={"select": "telegram_user_id", "consent": "eq.true", "limit": "1000"}
            ) or []

            groups = db_request(
                "GET", "ad_groups",
                params={"select": "chat_id", "enabled": "eq.true", "limit": "1000"}
            ) or []

            ads = db_request(
                "GET", "advertisements",
                params={"select": "id,status", "order": "id.desc", "limit": "5"}
            ) or []

            send_telegram(token, "sendMessage", {
                "chat_id": chat_id,
                "text": (
                    "📊 NOVA GUARD AD STATS\n\n"
                    f"👤 Opt-in Users: {len(users)}\n"
                    f"👥 Enabled Groups: {len(groups)}\n"
                    f"📢 Recent Ads: {len(ads)}\n"
                    + "\n".join(
                        f"Ad #{ad['id']} — {ad['status']}"
                        for ad in ads
                    )
                )
            })
            return True

    return False
