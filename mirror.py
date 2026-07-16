import asyncio
import html
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from telethon import TelegramClient, events, functions
from telethon.tl.types import MessageMediaWebPage, ReactionEmoji

load_dotenv()

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
SOURCE = os.environ.get("SOURCE", "")
DEST = os.environ.get("DEST", "")

HEADER = os.environ.get("HEADER", "").strip()
FOOTER = os.environ.get("FOOTER", "").strip().replace("\\n", "\n")

KEYWORDS = [k.strip() for k in os.environ.get("KEYWORDS", "").split(",") if k.strip()]
BLACKLIST = [k.strip() for k in os.environ.get("BLACKLIST", "").split(",") if k.strip()]


def env_flag(name: str) -> bool:
    return os.environ.get(name, "false").strip().lower() in ("1", "true", "yes")


REMOVE_TAGS = env_flag("REMOVE_TAGS")
REMOVE_LINKS = env_flag("REMOVE_LINKS")
TEMPLATE = env_flag("TEMPLATE")
SAVE_SKIPPED = env_flag("SAVE_SKIPPED")
NO_MEDIA = env_flag("NO_MEDIA")
DELETE_SYNC = env_flag("DELETE_SYNC")
AUTO_PIN = env_flag("AUTO_PIN")

PIN_KEYWORDS = [k.strip() for k in os.environ.get("PIN_KEYWORDS", "").split(",") if k.strip()]
PIN_RE = (
    re.compile(r"\b(" + "|".join(re.escape(k) for k in PIN_KEYWORDS) + r")\b", re.IGNORECASE)
    if PIN_KEYWORDS
    else None
)

try:
    MAX_AGE_MIN = int(os.environ.get("MAX_AGE_MIN", "10"))
except ValueError:
    MAX_AGE_MIN = 10

STARTED_AT = time.time()

MARKET_HOURS = env_flag("MARKET_HOURS")
MARKET_OPEN = os.environ.get("MARKET_OPEN", "00:00").strip()
MARKET_CLOSE = os.environ.get("MARKET_CLOSE", "23:00").strip()

MSG_OPEN = os.environ.get("MSG_OPEN", "🟢 <b>MARKET OPEN</b>").replace("\\n", "\n")
MSG_CLOSE = os.environ.get("MSG_CLOSE", "🔴 <b>DAILY CLOSE</b>").replace("\\n", "\n")
MSG_WEEKEND = os.environ.get("MSG_WEEKEND", "🔴 <b>WEEKEND CLOSE</b>").replace("\\n", "\n")

REPLACE_FROM = os.environ.get("REPLACE_FROM", "").strip()
REPLACE_TO = os.environ.get("REPLACE_TO", "").strip()

REACTIONS = [e.strip() for e in os.environ.get("REACTIONS", "").split(",") if e.strip()]

KEYWORD_RE = (
    re.compile(r"\b(" + "|".join(re.escape(k) for k in KEYWORDS) + r")\b", re.IGNORECASE)
    if KEYWORDS
    else None
)
BLACKLIST_RE = (
    re.compile(r"\b(" + "|".join(re.escape(k) for k in BLACKLIST) + r")\b", re.IGNORECASE)
    if BLACKLIST
    else None
)
TAG_RE = re.compile(r"@\w+")
URL_RE = re.compile(r"(?:https?://|www\.|t\.me/)\S+", re.IGNORECASE)
ANCHOR_RE = re.compile(r"<a\s[^>]*>.*?</a>", re.IGNORECASE | re.DOTALL)

PAIR_RE = re.compile(r"\b(GOLD|XAUUSD|[A-Z]{6,7})\s*[-/ ]?\s*(BUY|SELL)\b", re.IGNORECASE)
NUM = r"(?:\d{2,7}(?:[.,]\d+)?|\d[.,]\d+)"
ENTRY_RE = re.compile(
    r"(?:ENTRY|@|NOW|PRICE)\s*[:\-]?\s*(" + NUM + r")(?:\s*/\s*(" + NUM + r"))?",
    re.IGNORECASE,
)
TP_RE = re.compile(r"\bTP\s*(\d)?[\s:\-]+(" + NUM + r"|OPEN)\b", re.IGNORECASE)
SL_RE = re.compile(r"\b(?:SL|STOP\s*LOSS)\s*[:\-]?\s*(" + NUM + r")", re.IGNORECASE)
STATUS_RE = re.compile(r"\b(HIT|CLOSED?|PROFIT|RUNNING|BREAK\s*EVEN|CANCEL\w*)\b", re.IGNORECASE)

MAP_FILE = Path(__file__).with_name("mapping.json")


def load_mapping() -> dict:
    try:
        return {int(k): v for k, v in json.loads(MAP_FILE.read_text()).items()}
    except Exception:
        return {}


def save_mapping() -> None:
    try:
        items = list(mapping.items())[-1000:]
        MAP_FILE.write_text(json.dumps({str(k): v for k, v in items}))
    except Exception:
        pass


mapping = load_mapping()

paused = False
stats = {"sent": 0, "skipped": 0, "edited": 0}
last_pinned = None

client = TelegramClient("mirror_session", API_ID, API_HASH)
client.parse_mode = "html"


def clean_status_line(line: str) -> str:
    line = TAG_RE.sub("", URL_RE.sub("", line))
    return re.sub(r"\s{2,}", " ", line).strip()


def try_template(raw: str):
    m = PAIR_RE.search(raw)
    if not m:
        return None
    pair = m.group(1).upper()
    direction = m.group(2).upper()
    entry = ENTRY_RE.search(raw)
    tps = TP_RE.findall(raw)
    sl = SL_RE.search(raw)
    if not (entry or tps or sl):
        return None

    icon = "🟢" if direction == "BUY" else "🔴"

    lines = ["⚜️═══ <b>GOLD SIGNAL</b> ═══⚜️", ""]
    lines.append(f"{icon} <b>{direction}</b>   {pair}")
    if entry:
        rng = entry.group(1) + (f" / {entry.group(2)}" if entry.group(2) else "")
        lines.append(f"🎯 Entry  <code>{rng}</code>")
    if tps:
        lines.append("")
        for i, (n, price) in enumerate(tps, start=1):
            label = f"TP{n}" if n else f"TP{i}"
            lines.append(f"✅ {label}   <code>{price.upper()}</code>")
    if sl:
        lines.append("")
        lines.append(f"🛑 SL    <code>{sl.group(1)}</code>")

    status_lines = [
        clean_status_line(line)
        for line in raw.splitlines()
        if STATUS_RE.search(line)
    ]
    status_lines = [s for s in status_lines if s]
    if status_lines:
        lines.append("")
        lines.extend(html.escape(s) for s in status_lines)

    lines.append("⚜️════════════════⚜️")
    return "\n".join(lines)


def clean_text(msg) -> str:
    text = msg.text or ""
    if REPLACE_FROM:
        text = text.replace(REPLACE_FROM, REPLACE_TO)
    if REMOVE_LINKS:
        text = ANCHOR_RE.sub("", text)
        text = URL_RE.sub("", text)
    if REMOVE_TAGS:
        text = TAG_RE.sub("", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def build_caption(msg) -> str:
    body = None
    if TEMPLATE:
        body = try_template(msg.raw_text or "")
    if body is None:
        body = clean_text(msg)

    parts = []
    if HEADER:
        parts.append(html.escape(HEADER))
    if body:
        parts.append(body)
    if FOOTER:
        parts.append(html.escape(FOOTER))
    return "\n\n".join(parts)


def passes_filter(msg) -> bool:
    has_real_media = msg.media and not isinstance(msg.media, MessageMediaWebPage)
    if not has_real_media and not msg.message:
        return False
    if KEYWORD_RE and not KEYWORD_RE.search(msg.raw_text or ""):
        return False
    if BLACKLIST_RE and BLACKLIST_RE.search(msg.raw_text or ""):
        return False
    return True


async def add_reactions(sent):
    if not REACTIONS:
        return
    try:
        await client(functions.messages.SendReactionRequest(
            peer=sent.peer_id,
            msg_id=sent.id,
            big=False,
            reaction=[ReactionEmoji(emoticon=e) for e in REACTIONS],
        ))
    except Exception as exc:
        print(f"[!] Could not react to {sent.id}: {exc}")


async def maybe_pin(msg, sent):
    global last_pinned
    if not AUTO_PIN:
        return
    if PIN_RE and not PIN_RE.search(msg.raw_text or ""):
        return
    try:
        if last_pinned:
            try:
                await client.unpin_message(DEST, last_pinned)
            except Exception:
                pass
        await client.pin_message(DEST, sent.id, notify=False)
        last_pinned = sent.id
        print(f"[pin] Pinned message {sent.id}")
    except Exception as exc:
        print(f"[!] Could not pin {sent.id}: {exc}")


async def send_copy(msg):
    caption = build_caption(msg)
    has_real_media = msg.media and not isinstance(msg.media, MessageMediaWebPage)
    if has_real_media and not NO_MEDIA:
        sent = await client.send_file(DEST, file=msg.media, caption=caption)
    else:
        if not (msg.message or "").strip():
            return None
        preview = (not REMOVE_LINKS) and isinstance(msg.media, MessageMediaWebPage)
        sent = await client.send_message(DEST, caption, link_preview=preview)
    mapping[msg.id] = sent.id
    save_mapping()
    await add_reactions(sent)
    await maybe_pin(msg, sent)
    return sent


@client.on(events.NewMessage(chats=SOURCE))
async def on_new(event):
    msg = event.message
    if MAX_AGE_MIN > 0 and msg.date and (time.time() - msg.date.timestamp()) > MAX_AGE_MIN * 60:
        print(f"[old] Ignored old message {msg.id}")
        return
    if not passes_filter(msg):
        stats["skipped"] += 1
        if msg.raw_text or msg.media:
            print(f"[-] Skipped message {msg.id} (did not pass the filter)")
            if SAVE_SKIPPED:
                try:
                    await client.forward_messages("me", msg)
                except Exception as exc:
                    print(f"[!] Could not save message {msg.id}: {exc}")
        return
    if paused:
        print(f"[||] Bot paused — held message {msg.id}")
        return
    try:
        if await send_copy(msg):
            stats["sent"] += 1
            print(f"[+] Forwarded message {msg.id}")
    except Exception as exc:
        print(f"[!] Error copying message {msg.id}: {exc}")


@client.on(events.MessageEdited(chats=SOURCE))
async def on_edit(event):
    msg = event.message
    if paused or not passes_filter(msg):
        return
    try:
        dest_id = mapping.get(msg.id)
        if dest_id:
            await client.edit_message(DEST, dest_id, build_caption(msg))
            stats["edited"] += 1
            print(f"[~] Edited message {msg.id} (update)")
        elif await send_copy(msg):
            stats["sent"] += 1
            print(f"[+] Forwarded message {msg.id} (after edit)")
    except Exception as exc:
        if "not modified" not in str(exc).lower():
            print(f"[!] Error updating message {msg.id}: {exc}")


@client.on(events.MessageDeleted(chats=SOURCE))
async def on_delete(event):
    if not DELETE_SYNC:
        return
    for src_id in event.deleted_ids:
        dest_id = mapping.get(src_id)
        if not dest_id:
            continue
        try:
            await client.delete_messages(DEST, dest_id)
            print(f"[x] Deleted our copy of message {src_id}")
        except Exception as exc:
            print(f"[!] Could not delete copy of {src_id}: {exc}")
        mapping.pop(src_id, None)
        save_mapping()


HELP_TEXT = (
    "🤖 <b>Control commands</b>\n"
    "/status — status and stats\n"
    "/pause — pause forwarding\n"
    "/resume — resume forwarding\n"
    "/help — this list"
)


@client.on(events.NewMessage(chats="me", outgoing=True))
async def on_command(event):
    text = (event.raw_text or "").strip()
    if not text.startswith("/"):
        return
    global paused
    cmd = text.split()[0].lower()

    if cmd in ("/status", "/stats"):
        state = "Paused ⏸️" if paused else "Running ✅"
        await event.respond(
            f"📊 <b>Status:</b> {state}\n"
            f"Source: @{SOURCE}\n"
            f"Destination: @{DEST}\n"
            f"Filter: {' / '.join(KEYWORDS) or 'none'}\n"
            f"───────────\n"
            f"✅ Forwarded: {stats['sent']}\n"
            f"🚫 Skipped: {stats['skipped']}\n"
            f"✏️ Updates: {stats['edited']}"
        )
    elif cmd == "/pause":
        paused = True
        await event.respond("⏸️ Bot paused. Send /resume to continue.")
    elif cmd == "/resume":
        paused = False
        await event.respond("▶️ Bot resumed.")
    elif cmd == "/help":
        await event.respond(HELP_TEXT)


def market_message_for(dt):
    if not MARKET_HOURS:
        return None
    hm = dt.strftime("%H:%M")
    wd = dt.weekday()
    if hm == MARKET_OPEN and wd in (0, 1, 2, 3, 4):
        return MSG_OPEN
    if hm == MARKET_CLOSE:
        if wd == 4:
            return MSG_WEEKEND
        if wd in (0, 1, 2, 3):
            return MSG_CLOSE
    return None


async def market_scheduler():
    last_key = None
    while True:
        try:
            now = datetime.now()
            key = now.strftime("%Y-%m-%d %H:%M")
            if key != last_key:
                last_key = key
                msg = market_message_for(now)
                if msg:
                    await client.send_message(DEST, msg)
                    print(f"[market] posted announcement at {now:%H:%M}")
        except Exception as exc:
            print(f"[!] market scheduler error: {exc}")
        await asyncio.sleep(20)


def main():
    client.start()
    print(f"Running... watching new messages from @{SOURCE} and forwarding to @{DEST}")
    if KEYWORDS:
        print(f"Filter: only messages containing {' / '.join(KEYWORDS)}")
    features = []
    if TEMPLATE:
        features.append("clean template")
    if REMOVE_LINKS:
        features.append("strip links")
    if REMOVE_TAGS:
        features.append("strip tags")
    if NO_MEDIA:
        features.append("block media")
    if SAVE_SKIPPED:
        features.append("save skipped")
    features.append("edit tracking")
    features.append("remote control")
    if MAX_AGE_MIN > 0:
        features.append(f"skip old (>{MAX_AGE_MIN}m)")
    if MARKET_HOURS:
        features.append(f"market hours ({MARKET_OPEN}/{MARKET_CLOSE})")
    if REACTIONS:
        features.append("auto reactions " + "".join(REACTIONS))
    if DELETE_SYNC:
        features.append("delete sync")
    if AUTO_PIN:
        features.append("auto pin")
    print("Enabled: " + " + ".join(features))
    print("Control: send /status, /pause or /resume in your Saved Messages")
    print("(Ctrl+C to stop)")
    if MARKET_HOURS:
        client.loop.create_task(market_scheduler())
    client.run_until_disconnected()


if __name__ == "__main__":
    main()
