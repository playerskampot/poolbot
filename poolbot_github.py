import os
import json
import logging
from datetime import datetime, timedelta

from dotenv import load_dotenv
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# --- Load environment variables ---
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
GROUP_CHAT_ID = int(os.getenv("GROUP_CHAT_ID"))
TOPIC_8BALL = int(os.getenv("TOPIC_8BALL"))
TOPIC_8BALL_MIXED = int(os.getenv("TOPIC_8BALL_MIXED"))
TOPIC_9BALL = int(os.getenv("TOPIC_9BALL"))

# --- Logging ---
logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO
)

# --- Persistence file ---
DATA_FILE = "tournaments.json"

def load_data():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"tournaments": {}, "registrations": {}, "pinned": {}}

def save_data(data):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)

DATA = load_data()

# --- Tournament utils ---
def tournament_text(tid: str) -> str:
    t = DATA["tournaments"][tid]
    players = DATA["registrations"].get(tid, [])
    players_list = "\n".join(f"• {p}" for p in players) or "No players yet."
    return (
        f"<b>{t['name']}</b>\n"
        f"📅 {t['date']} at {t['time']}\n\n"
        f"<b>Registered Players:</b>\n{players_list}"
    )

def get_topic_id(tid: str) -> int:
    t = DATA["tournaments"][tid]
    if "9-ball" in t["name"].lower():
        return TOPIC_9BALL
    elif "mixed" in t["name"].lower():
        return TOPIC_8BALL_MIXED
    else:
        return TOPIC_8BALL

# --- Bot Handlers ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Pool Tournament Bot is running 🏆")

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    tid = query.data
    context.user_data["register_tid"] = tid
    await query.message.reply_text("Please type your name to register:")

async def register_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tid = context.user_data.get("register_tid")
    if not tid:
        return
    name = update.message.text.strip()
    if not name:
        return
    DATA["registrations"].setdefault(tid, [])
    if name not in DATA["registrations"][tid]:
        DATA["registrations"][tid].append(name)
        save_data(DATA)
        await update.message.reply_text(f"✅ You are registered as {name}.")
        await update_tournament_post(context, tid)
    else:
        await update.message.reply_text("⚠️ You are already registered.")
    context.user_data.pop("register_tid", None)

# --- Posting and Pinning ---
async def update_tournament_post(context: ContextTypes.DEFAULT_TYPE, tid: str):
    """Update pinned tournament message with player list."""
    text = tournament_text(tid)
    keyboard = InlineKeyboardMarkup(
        [[InlineKeyboardButton("Register", callback_data=tid)]]
    )
    topic_id = get_topic_id(tid)

    # Unpin old message if exists
    if tid in DATA["pinned"]:
        try:
            await context.bot.unpin_chat_message(GROUP_CHAT_ID, DATA["pinned"][tid])
        except Exception:
            pass

    sent = await context.bot.send_message(
        chat_id=GROUP_CHAT_ID,
        text=text,
        parse_mode="HTML",
        reply_markup=keyboard,
        message_thread_id=topic_id,
    )
    await context.bot.pin_chat_message(GROUP_CHAT_ID, sent.message_id)
    DATA["pinned"][tid] = sent.message_id
    save_data(DATA)

async def job_post_tournament(app: Application, tid: str):
    """Scheduler job to announce a tournament."""
    try:
        await update_tournament_post(app, tid)
        logging.info(f"Announcement posted for {tid}")
    except Exception as e:
        logging.error(f"Failed to send message for {tid}: {e}")

# --- Scheduler setup ---
def preload_tournaments():
    """Generate all tournaments for the year (Fridays 9-ball, alternating Mondays)."""
    now = datetime.now()
    year = now.year
    tournaments = {}

    # Every Friday = 9-ball
    d = datetime(year, now.month, now.day)
    while d.weekday() != 4:
        d += timedelta(days=1)
    while d.year == year:
        tid = d.strftime("%Y%m%d1900") + "_9-ball"
        tournaments[tid] = {"name": "🎱 9-ball", "date": d.strftime("%Y-%m-%d"), "time": "19:00"}
        d += timedelta(days=7)

    # Mondays alternating (8-ball / Mixed Doubles)
    d = datetime(year, now.month, now.day)
    while d.weekday() != 0:
        d += timedelta(days=1)
    toggle = True
    while d.year == year:
        if toggle:
            tid = d.strftime("%Y%m%d1900") + "_8-ball"
            tournaments[tid] = {"name": "🎱 8-ball", "date": d.strftime("%Y-%m-%d"), "time": "19:00"}
        else:
            tid = d.strftime("%Y%m%d1900") + "_8-ball Mixed Doubles"
            tournaments[tid] = {"name": "🎱 8-ball Mixed Doubles", "date": d.strftime("%Y-%m-%d"), "time": "19:00"}
        toggle = not toggle
        d += timedelta(days=14)

    DATA["tournaments"] = tournaments
    save_data(DATA)

def main():
    preload_tournaments()
    app = Application.builder().token(BOT_TOKEN).build()
    scheduler = AsyncIOScheduler(timezone="Asia/Phnom_Penh")
    scheduler.start()

    # Schedule tournament announcements (post 5 days before event)
    for tid, t in DATA["tournaments"].items():
        event_date = datetime.strptime(t["date"] + " " + t["time"], "%Y-%m-%d %H:%M")
        post_time = event_date - timedelta(days=5)
        if post_time > datetime.now():
            scheduler.add_job(job_post_tournament, "date", run_date=post_time, args=[app, tid])

    # Handlers
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, register_name))

    logging.info("Bot started...")
    app.run_polling()

if __name__ == "__main__":
    main()
