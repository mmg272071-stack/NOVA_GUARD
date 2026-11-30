from pathlib import Path

p = Path("bot.py")
s = p.read_text()

# Add imports
if "import re\n" not in s:
    s = s.replace("import os\n", "import os\nimport re\nimport ipaddress\n", 1)

if "from urllib.parse import urlparse" not in s:
    s = s.replace(
        "from collections import defaultdict, deque\n",
        "from collections import defaultdict, deque\nfrom urllib.parse import urlparse\n",
        1
    )

# Link protection rules
helper = r'''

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

'''

if "def has_suspicious_link(message, text):" not in s:
    anchor = "def process_update(data):\n"
    if anchor not in s:
        raise SystemExit("PATCH FAILED: process_update not found")
    s = s.replace(anchor, helper + "\n" + anchor, 1)

# Read captions as well as normal text
old_text = '    text = message.get("text", "")\n'
new_text = '    text = message.get("text") or message.get("caption", "")\n'

if old_text in s:
    s = s.replace(old_text, new_text, 1)
elif new_text not in s:
    raise SystemExit("PATCH FAILED: message text line not found")

# Check suspicious links before spam detection, for non-admin members only
old_block = '''            if not admin:
                if is_spam(chat_id, user_id, text):
                    if message_id:
                        delete_spam(chat_id, message_id)

                    restrict_spammer(chat_id, user_id)
                    return
'''

new_block = '''            if not admin:
                if has_suspicious_link(message, text):
                    if message_id:
                        delete_link_message(chat_id, message_id)
                    return

                if is_spam(chat_id, user_id, text):
                    if message_id:
                        delete_spam(chat_id, message_id)

                    restrict_spammer(chat_id, user_id)
                    return
'''

if old_block in s:
    s = s.replace(old_block, new_block, 1)
elif new_block not in s:
    raise SystemExit("PATCH FAILED: anti-spam block not found")

p.write_text(s)
print("NOVA GUARD V1.3 PATCH OK")
