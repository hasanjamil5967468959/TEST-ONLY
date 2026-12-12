import json
import logging
import os
import asyncio
from datetime import datetime
from pathlib import Path

import aiohttp
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

# =====================================================================
#  ⚙️ CONFIG
# =====================================================================

BOT_TOKEN = "7952227492:AAETWIX5h-0ex7s6mDrfrmLaFdYolBn6jRE"
ADMIN_IDS = [7274423729]
WATCH_INTERVAL = 2  # সেকেন্ড

# =====================================================================
#  VALIDATION & SETUP
# =====================================================================

DATA_FILE = Path(__file__).parent / "firebase_guard_data.json"

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
log = logging.getLogger("guard")

def validate_config():
    if not isinstance(BOT_TOKEN, str) or BOT_TOKEN.startswith("PASTE_"):
        raise SystemExit("❌ BOT_TOKEN সঠিকভাবে বসাও।")
    cleaned = []
    for x in ADMIN_IDS:
        if isinstance(x, str) and x.strip().isdigit(): cleaned.append(int(x.strip()))
        elif isinstance(x, int): cleaned.append(x)
    return set(cleaned)

ADMIN_ID_SET = validate_config()

# =====================================================================
#  STORAGE
# =====================================================================

def _load_data():
    if not DATA_FILE.exists(): return {"databases": {}, "users": {}}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            data.setdefault("databases", {})
            data.setdefault("users", {})
            return data
    except Exception:
        return {"databases": {}, "users": {}}

def _save_data(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

# ---- User permission helpers ----
def user_allow(uid):
    data = _load_data()
    data["users"][str(uid)] = {"allowed_at": datetime.utcnow().isoformat()}
    _save_data(data)

def user_remove(uid):
    data = _load_data()
    if str(uid) in data["users"]:
        del data["users"][str(uid)]
        _save_data(data)
        return True
    return False

def user_all(): return _load_data()["users"]

def is_allowed(uid):
    return str(uid) in user_all()

# ---- Database helpers ----
def db_add(fid, url, snapshot):
    data = _load_data()
    data["databases"][fid] = {
        "url": url,
        "added_at": datetime.utcnow().isoformat(),
        "snapshot": snapshot or {},
    }
    _save_data(data)

def db_remove(fid):
    data = _load_data()
    if fid in data["databases"]:
        del data["databases"][fid]
        _save_data(data)
        return True
    return False

def db_all(): return _load_data()["databases"]
def db_get(fid): return _load_data()["databases"].get(fid)

def db_update_snapshot(fid, snapshot):
    data = _load_data()
    if fid in data["databases"]:
        data["databases"][fid]["snapshot"] = snapshot
        _save_data(data)

# =====================================================================
#  GUARD HELPERS
# =====================================================================

def normalize_url(raw: str) -> str:
    url = raw.strip().rstrip("/")
    if url.lower().endswith(".json"): url = url[:-5]
    if not url.startswith("http"): url = "https://" + url
    if (".firebaseio.com" not in url and "firebasedatabase.app" not in url and ".firebaseapp.com" not in url):
        host = url.replace("https://", "").replace("http://", "")
        url = f"https://{host}.firebaseio.com"
    return url

async def fetch_all(session, url):
    async with session.get(f"{url}/.json", timeout=aiohttp.ClientTimeout(total=12)) as r:
        r.raise_for_status()
        try: data = await r.json(content_type=None)
        except Exception: data = None
        return data or {}

async def put_path(session, url, path, value):
    try:
        async with session.put(f"{url}/{path}.json", json=value, timeout=aiohttp.ClientTimeout(total=12)) as r:
            return r.status in (200, 204)
    except Exception: return False

def deep_equal(a, b):
    try: return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    except Exception: return a == b

def is_device_path(path):
    parts = [p.lower() for p in path.split("/") if p]
    return "devices" in parts or "device" in parts

async def recursive_guard(session, url, current_obj, snap_obj, current_path, changes):
    for key, snap_val in snap_obj.items():
        child_path = f"{current_path}/{key}" if current_path else key
        remote_val = current_obj.get(key)

        if is_device_path(child_path):
            continue

        if not deep_equal(remote_val, snap_val):
            if isinstance(remote_val, dict) and isinstance(snap_val, dict):
                await recursive_guard(session, url, remote_val, snap_val, child_path, changes)
            else:
                if await put_path(session, url, child_path, snap_val):
                    changes.append({"action": "restored", "path": child_path})

async def guard_firebase(session, fid, fb):
    url = fb["url"]
    snap = fb.get("snapshot") or {}
    changes = []

    try: current = await fetch_all(session, url)
    except Exception: return [{"action": "error", "path": "(fetch error)"}]

    await recursive_guard(session, url, current, snap, "", changes)
    return changes

# =====================================================================
#  BOT HANDLERS
# =====================================================================

_session: aiohttp.ClientSession | None = None

def is_admin(update: Update) -> bool:
    return bool(update.effective_user) and update.effective_user.id in ADMIN_ID_SET

def is_authorized(update: Update) -> bool:
    """Admin অথবা allowed user হলে True"""
    if not update.effective_user: return False
    uid = update.effective_user.id
    return uid in ADMIN_ID_SET or is_allowed(uid)

async def deny(update: Update):
    await update.message.reply_text(
        "⛔ তুমি admin নও এবং তোমাকে permission দেওয়া হয়নি।\n"
        "Admin-এর কাছে permission চাও।"
    )

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return await deny(update)
    await update.message.reply_text(
        "🔥 *Firebase Guard Bot* 🛡️\n\n"
        "✅ `devices` ফোল্ডার সম্পূর্ণ ফ্রি।\n"
        "✅ নতুন কি (Key) অ্যাড করলে বট কিছু করবে না।\n"
        "✅ কিন্তু পুরনো কি-এর ভেতরের `expiry_time` বা `duration_days` কেউ চেঞ্জ করলে রিস্টোর হবে।\n\n"
        "📌 *DB Commands:*\n"
        "/add `<url>` `<ID>` — নতুন DB প্রোটেক্ট\n"
        "/update `<ID>` — স্ন্যাপশট আপডেট\n"
        "/remove `<ID>` — DB সরাও\n"
        "/list — সব DB\n"
        "/status — স্ট্যাটাস\n\n"
        "👥 *Permission (শুধু Admin):*\n"
        "/allow `<user_id>` — ইউজারকে পারমিশন দাও\n"
        "/deny `<user_id>` — পারমিশন বাতিল করো\n"
        "/users — পারমিশনপ্রাপ্ত ইউজার লিস্ট",
        parse_mode="Markdown",
    )

async def cmd_add(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return await deny(update)
    if len(ctx.args) != 2: return await update.message.reply_text("Usage: `/add <url> <ID>`", parse_mode="Markdown")
    raw_url, fid = ctx.args[0], ctx.args[1]
    if db_get(fid): return await update.message.reply_text(f"⚠️ ID `{fid}` আগেই আছে।", parse_mode="Markdown")

    url = normalize_url(raw_url)
    await update.message.reply_text(f"⏳ Connecting to `{url}`...", parse_mode="Markdown")
    try: snap = await fetch_all(_session, url)
    except Exception as e: return await update.message.reply_text(f"❌ Connection failed:\n`{e}`", parse_mode="Markdown")

    db_add(fid, url, snap)
    await update.message.reply_text(f"✅ *Firebase সুরক্ষিত হয়েছে!*\n🆔 ID: `{fid}`\n📦 Keys: {len(snap)}\n🛡️ Watchdog Interval: {WATCH_INTERVAL}s", parse_mode="Markdown")

async def cmd_update(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return await deny(update)
    if not ctx.args: return await update.message.reply_text("Usage: `/update <ID>`", parse_mode="Markdown")
    fid = ctx.args[0]; fb = db_get(fid)
    if not fb: return await update.message.reply_text(f"❌ `{fid}` নেই।", parse_mode="Markdown")
    try:
        snap = await fetch_all(_session, fb["url"])
        db_update_snapshot(fid, snap)
        await update.message.reply_text(f"🔄 স্ন্যাপশট আপডেট হয়েছে `{fid}`!\nএখন থেকে সব ডাটা লকড।", parse_mode="Markdown")
    except Exception as e: await update.message.reply_text(f"❌ Error: {e}")

async def cmd_remove(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return await deny(update)
    if not ctx.args: return
    if db_remove(ctx.args[0]): await update.message.reply_text(f"🗑️ `{ctx.args[0]}` সরানো হয়েছে।")

async def cmd_list(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return await deny(update)
    all_db = db_all()
    if not all_db: return await update.message.reply_text("কোনো DB নেই।")
    text = "*আপনার সুরক্ষিত DB:*\n\n"
    for i, (fid, fb) in enumerate(all_db.items(), 1):
        text += f"{i}. `{fid}`\n   {fb['url']}\n"
    await update.message.reply_text(text, parse_mode="Markdown")

async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_authorized(update): return await deny(update)
    all_db = db_all()
    if not all_db: return await update.message.reply_text("কোনো DB নেই।")
    text = f"🛡️ *Watchdog Status*\nInterval: {WATCH_INTERVAL}s\n\n"
    for fid, fb in all_db.items():
        text += f"• `{fid}`\n"
    await update.message.reply_text(text, parse_mode="Markdown")

# ---------- Permission Commands (Admin only) ----------

async def cmd_allow(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update): return await deny(update)
    if not ctx.args: return await update.message.reply_text("Usage: `/allow <user_id>`", parse_mode="Markdown")
    target = ctx.args[0].strip()
    if not target.isdigit(): return await update.message.reply_text("❌ user_id সংখ্যা হতে হবে।")
    if int(target) in ADMIN_ID_SET:
        return await update.message.reply_text("ℹ️ এই ইউজার তো আগেই admin।")
    user_allow(target)
    await update.message.reply_text(f"✅ ইউজার `{target}` কে permission দেওয়া হয়েছে।", parse_mode="Markdown")

async def cmd_deny(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update): return await deny(update)
    if not ctx.args: return await update.message.reply_text("Usage: `/deny <user_id>`", parse_mode="Markdown")
    target = ctx.args[0].strip()
    if user_remove(target):
        await update.message.reply_text(f"🚫 ইউজার `{target}` এর permission বাতিল হয়েছে।", parse_mode="Markdown")
    else:
        await update.message.reply_text(f"⚠️ `{target}` এর কোনো permission ছিল না।", parse_mode="Markdown")

async def cmd_users(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update): return await deny(update)
    users = user_all()
    if not users: return await update.message.reply_text("কোনো allowed user নেই।")
    text = "👥 *Allowed Users:*\n\n"
    for i, (uid, info) in enumerate(users.items(), 1):
        text += f"{i}. `{uid}` — {info.get('allowed_at','?')[:10]}\n"
    await update.message.reply_text(text, parse_mode="Markdown")

async def watchdog(ctx: ContextTypes.DEFAULT_TYPE):
    all_db = db_all()
    for fid, fb in all_db.items():
        try:
            changes = await guard_firebase(_session, fid, fb)
            if changes:
                summary = ", ".join(f"{c['action']} {c['path']}" for c in changes)
                msg = f"🚨 *সতর্কতা! কেউ ডাটা পরিবর্তনের চেষ্টা করেছে* 🚨\n\n🆔 DB: `{fid}`\n⚙️ অ্যাকশন: `{summary}`\n\n✅ বট ডাটা ঠিক করে দিয়েছে।"
                # সব admin + allowed users কে notify
                notify_ids = set(ADMIN_ID_SET) | {int(u) for u in user_all().keys() if str(u).isdigit()}
                for uid in notify_ids:
                    try: await ctx.bot.send_message(uid, msg, parse_mode="Markdown")
                    except Exception: pass
        except Exception as e:
            log.error(f"Guard error [{fid}]: {e}")

# =====================================================================
#  MAIN EXECUTION
# =====================================================================

async def run_bot_polling():
    log.info("🚀 Starting Full Protection Bot...")
    global _session
    _session = aiohttp.ClientSession()

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("add", cmd_add))
    app.add_handler(CommandHandler("update", cmd_update))
    app.add_handler(CommandHandler("remove", cmd_remove))
    app.add_handler(CommandHandler("list", cmd_list))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("allow", cmd_allow))
    app.add_handler(CommandHandler("deny", cmd_deny))
    app.add_handler(CommandHandler("users", cmd_users))

    log.info("🔄 Taking initial snapshot on startup...")
    all_db = db_all()
    for fid, fb in all_db.items():
        try:
            snap = await fetch_all(_session, fb["url"])
            db_update_snapshot(fid, snap)
            log.info(f"✅ Snapshot updated on startup for {fid}")
        except Exception as e:
            log.error(f"❌ Failed to update snapshot on startup for {fid}: {e}")

    app.job_queue.run_repeating(watchdog, interval=WATCH_INTERVAL, first=WATCH_INTERVAL)

    await app.initialize()
    await app.start()

    try: await app.bot.delete_webhook(drop_pending_updates=True)
    except Exception: pass

    offset = 0
    while True:
        try:
            updates = await app.bot.get_updates(offset=offset, timeout=30)
            for update in updates:
                offset = update.update_id + 1
                await app.process_update(update)
            await asyncio.sleep(0.1)
        except Exception as e:
            log.error(f"Polling error: {e}")
            await asyncio.sleep(3)

if __name__ == "__main__":
    try: asyncio.run(run_bot_polling())
    except (KeyboardInterrupt, SystemExit): log.info("Bot stopped.")