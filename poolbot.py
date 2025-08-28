import os
import json
import logging
from datetime import datetime, timedelta

from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# -------------------------------
# Load environment variables
# -------------------------------
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
GROUP_CHAT_ID = int(os.getenv("GROUP_CHAT_ID"))
TOPIC_8BALL = int(os.getenv("TOPIC_8BALL"))
TOPIC_8BALL_MIXED = int(os.getenv("TOPIC_8BALL_MIXED"))
TOPIC_9BALL = int(os.getenv("TOPIC_9BALL"))

# -------------------------------
# Logging setup
# -------------------------------
logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# -------------------------------
# Persistence (JSON file)
# -------------------------------
DATA_FILE = "tournaments.json"

def load_data():
    if not os.path.exists(DATA_FILE):
        return {"tournaments": {}, "pending_registrations": {}}
    with open(DATA_FILE, "r") as f:
        return json.load(f)

def save_data():
    with open(DATA_FILE, "w") as f:
        json.dump(data, f, indent=2)

data = load_data()

# -------------------------------
# Tournament scheduling
# -------------------------------
scheduler = AsyncIOScheduler()

def preload_tournaments():
    """Generate tournaments for the rest of the year.
       Next Monday must be Mixed 8-ball, then alternate with normal 8-ball.
    """
    now = datetime.now()
    end = datetime(now.year, 12, 31, 23, 59)
    tournaments = {}

    # Every Friday -> 9-ball
    d = now
    while d <= end:
        if d.weekday() == 4:  # Friday
            tid = d.strftime("%Y%m%d1900") + "_9-ball"
            tournaments[tid] = {
                "title": "🎱 9-Ball Friday",
                "time": d.replace(hour=19, minute=0, second=0, microsecond=0).isoformat(),
                "players": [],
                "topic_id": TOPIC_9BALL,
                "message_id": None,
            }
        d += timedelta(days=1)

    # Mondays -> alternate Mixed / Normal, but start with Mixed next Monday
    # Find the first Monday after today
    d = now
    while d.weekday() != 0:
        d += timedelta(days=1)

    monday_toggle = False  # False = Mixed first, then True = Normal
    while d <= end:
        if monday_toggle:
            tid = d.strftime("%Y%m%d1900") + "_8-ball"
            tournaments[tid] = {
                "title": "🎱 8-Ball Monday",
                "time": d.replace(hour=19, minute=0).isoformat(),
                "players": [],
                "topic_id": TOPIC_8BALL,
                "message_id": None,
            }
        else:
            tid = d.strftime("%Y%m%d1900") + "_mixed"
            tournaments[tid] = {
                "title": "🎱 8-Ball Mixed Doubles",
                "time": d.replace(hour=19, minute=0).isoformat(),
                "players": [],
                "topic_id": TOPIC_8BALL_MIXED,
                "message_id": None,
            }
        monday_toggle = not monday_toggle
        d += timedelta(days=7)

    return tournaments

# merge preload with existing
data["tournaments"].update({k: v for k, v in preload_tournaments().items() if k not in data["tournaments"]})
save_data()

# -------------------------------
# Registration flow
# -------------------------------
async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    action, tid = query.data.split(":")
    if tid not in data["tournaments"]:
        await query.edit_message_text("Tournament not found.")
        return

    user_id = str(query.from_user.id)
    data["pending_registrations"][user_id] = {"tid": tid, "action": action}
    save_data()

    if action == "register":
        await query.message.reply_text("Please type the name you want to register with:")
    else:
        await query.message.reply_text("Please type the name you want to unregister:")

async def name_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = str(update.message.from_user.id)
    if user_id not in data["pending_registrations"]:
        return

    pending = data["pending_registrations"].pop(user_id)
    tid, action = pending["tid"], pending["action"]
    player_name = update.message.text.strip()
    tournament = data["tournaments"][tid]

    if action == "register":
        if player_name not in tournament["players"]:
            tournament["players"].append(player_name)
            await update.message.reply_text(f"✅ {player_name} registered for {tournament['title']}")
        else:
            await update.message.reply_text(f"⚠️ {player_name} is already registered.")
    elif action == "unregister":
        if player_name in tournament["players"]:
            tournament["players"].remove(player_name)
            await update.message.reply_text(f"❌ {player_name} unregistered from {tournament['title']}")
        else:
            await update.message.reply_text(f"⚠️ {player_name} was not registered.")

    save_data()
    await post_and_pin(context.application, tid)

# -------------------------------
# Posting tournaments
# -------------------------------
def schedule_tournaments(app: Application):
    """Schedule jobs for posting tournaments, and post the first upcoming one if within 5 days."""
    upcoming = []
    now = datetime.now()

    for tid, t in data["tournaments"].items():
        t_time = datetime.fromisoformat(t["time"])
        post_time = t_time - timedelta(days=5)

        if post_time > now:
            # Schedule normally
            scheduler.add_job(job_post_tournament, "date", run_date=post_time, args=[app, tid])
        elif post_time <= now < t_time:
            # Tournament is already within the 5-day window → should be posted immediately
            upcoming.append((t_time, tid))

    # Post the closest upcoming one
    if upcoming:
        next_tid = min(upcoming, key=lambda x: x[0])[1]
        app.job_queue.run_once(lambda ctx: job_post_tournament(app, next_tid), 1)

# -------------------------------
# Posting tournaments
# -------------------------------

def render_tournament_text(tournament: dict) -> str:
    """Generate the flyer-style text for a tournament."""
    # Parse date
    t_time = datetime.fromisoformat(tournament["time"])
    date_str = t_time.strftime("%A, %d %B at %H:%M")

    # Title
    title = tournament["title"]

    # Registered players
    players = tournament.get("players", [])
    max_slots = 16
    reserve_slots = 4

    # Build slots list
    slots_text = ""
    for i in range(1, max_slots + 1):
        if i <= len(players):
            slots_text += f"{i}. {players[i-1]}\n"
        else:
            slots_text += f"{i}.\n"

    # Build reserves list
    reserves_text = ""
    for r in range(1, reserve_slots + 1):
        idx = max_slots + r
        if idx <= len(players):
            reserves_text += f"R{r}. {players[idx-1]}\n"
        else:
            reserves_text += f"R{r}.\n"

    # Final message
    text = (
        f"<b>{title}</b>\n"
        f"📅 {date_str}\n"
        f"⏰ Please arrive by 18:45\n\n"
        f"Maximum {max_slots} players (+{reserve_slots} reserves)\n\n"
        f"Book your place now!\n"
        f"Press <b>Register</b> below and type your name when prompted.\n\n"
        f"<b>Players:</b>\n{slots_text}\n"
        f"<b>Reserves:</b>\n{reserves_text}"
    )
    return text



def build_keyboard(tid):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Register", callback_data=f"register:{tid}"),
            InlineKeyboardButton("❌ Unregister", callback_data=f"unregister:{tid}")
        ]
    ])


async def post_and_pin(app: Application, tid: str):
    tournament = data["tournaments"][tid]
    text = render_tournament_text(tournament)
    markup = build_keyboard(tid)

    # Unpin old messages
    for old_tid, old in data["tournaments"].items():
        if old.get("message_id") and old_tid != tid:
            try:
                await app.bot.unpin_chat_message(GROUP_CHAT_ID, old["message_id"])
                old["message_id"] = None
            except Exception as e:
                logger.warning(f"Could not unpin old message {old_tid}: {e}")

    # Post new
    sent = await app.bot.send_message(
        chat_id=GROUP_CHAT_ID,
        text=text,
        reply_markup=markup,
        parse_mode="HTML",
        message_thread_id=tournament["topic_id"]
    )

    await app.bot.pin_chat_message(GROUP_CHAT_ID, sent.message_id, disable_notification=True)
    tournament["message_id"] = sent.message_id
    save_data()


async def job_post_tournament(app: Application, tid: str):
    try:
        await post_and_pin(app, tid)
        logger.info(f"Tournament posted: {tid}")
    except Exception as e:
        logger.error(f"Failed to post tournament {tid}: {e}")

# -------------------------------
# Main
# -------------------------------
def main():
    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, name_handler))

    schedule_tournaments(app)
    scheduler.start()

    logger.info("Bot started ✅")
    app.run_polling()

if __name__ == "__main__":
    main()
