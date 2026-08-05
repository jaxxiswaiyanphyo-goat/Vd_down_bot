import os
import re
import json
import time
import logging
import asyncio
import sqlite3
from datetime import datetime, timedelta
from threading import Thread
from flask import Flask

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)
import yt_dlp

# --- LOGGING CONFIGURATION ---
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# --- ENVIRONMENT CONFIGURATION ---
BOT_TOKEN = os.getenv("BOT_TOKEN", "8519805558:AAElw27xzzvWet_PVvUrtQtJIdqxFHJoHSw")
ADMIN_ID = int(os.getenv("ADMIN_ID", "8060448903"))  # Replace with your Telegram numeric ID
FREE_DAILY_LIMIT = int(os.getenv("FREE_DAILY_LIMIT", "5")) # Downloads per day for free users
MAX_FREE_RESOLUTION = int(os.getenv("MAX_FREE_RESOLUTION", "720")) # 720p max for free users

# --- FLASK KEEP-ALIVE WEB SERVER (For 24/7 Free Hosting) ---
web_app = Flask(__name__)

@web_app.route('/')
def home():
    return "Bot is running 24/7!", 200

def run_web_server():
    port = int(os.environ.get("PORT", 8080))
    web_app.run(host="0.0.0.0", port=port)

# --- DATABASE MANAGER (SQLite) ---
DB_FILE = "downloader_bot.db"

def init_db():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    # Users Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            is_premium INTEGER DEFAULT 0,
            premium_expiry TEXT,
            daily_downloads INTEGER DEFAULT 0,
            last_download_date TEXT
        )
    """)
    conn.commit()
    conn.close()

def get_user(user_id, username=""):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT user_id, username, is_premium, premium_expiry, daily_downloads, last_download_date FROM users WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    today = datetime.utcnow().strftime("%Y-%m-%d")

    if not row:
        cursor.execute(
            "INSERT INTO users (user_id, username, is_premium, premium_expiry, daily_downloads, last_download_date) VALUES (?, ?, 0, NULL, 0, ?)",
            (user_id, username, today)
        )
        conn.commit()
        user_data = {"user_id": user_id, "username": username, "is_premium": False, "premium_expiry": None, "daily_downloads": 0, "last_download_date": today}
    else:
        is_prem = bool(row[2])
        prem_exp = row[3]
        
        # Check if premium expired
        if is_prem and prem_exp:
            exp_date = datetime.strptime(prem_exp, "%Y-%m-%d %H:%M:%S")
            if datetime.utcnow() > exp_date:
                is_prem = False
                cursor.execute("UPDATE users SET is_premium = 0, premium_expiry = NULL WHERE user_id = ?", (user_id,))
                conn.commit()

        # Reset daily download count if new day
        daily_cnt = row[4]
        last_date = row[5]
        if last_date != today:
            daily_cnt = 0
            cursor.execute("UPDATE users SET daily_downloads = 0, last_download_date = ? WHERE user_id = ?", (today, user_id))
            conn.commit()

        user_data = {
            "user_id": row[0],
            "username": row[1],
            "is_premium": is_prem,
            "premium_expiry": row[3] if is_prem else None,
            "daily_downloads": daily_cnt,
            "last_download_date": today
        }
    conn.close()
    return user_data

def increment_user_download(user_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET daily_downloads = daily_downloads + 1 WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()

def set_premium(user_id, days):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    expiry = datetime.utcnow() + timedelta(days=days)
    expiry_str = expiry.strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute("INSERT OR REPLACE INTO users (user_id, is_premium, premium_expiry, daily_downloads, last_download_date) VALUES (?, 1, ?, 0, ?)",
                   (user_id, expiry_str, datetime.utcnow().strftime("%Y-%m-%d")))
    conn.commit()
    conn.close()

def remove_premium_db(user_id):
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET is_premium = 0, premium_expiry = NULL WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()

def get_stats():
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM users")
    total_users = cursor.fetchone()[0]
    cursor.execute("SELECT COUNT(*) FROM users WHERE is_premium = 1")
    premium_users = cursor.fetchone()[0]
    conn.close()
    return total_users, premium_users

# --- CACHE FOR EXTRACTED VIDEO METADATA ---
# Format: { f"{user_id}_{timestamp}": { "url": url, "info": info_dict } }
URL_CACHE = {}

# --- HELPER FUNCTIONS ---
def is_valid_url(url: str) -> bool:
    regex = r"^(https?://)?(www\.)?[-a-zA-Z0-9@:%._\+~#=]{1,256}\.[a-zA-Z0-9()]{1,6}\b([-a-zA-Z0-9()@:%_\+.~#?&//=]*)$"
    return bool(re.match(regex, url))

def sanitize_filename(filename: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "", filename)

# --- BOT COMMAND HANDLERS ---
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    u_data = get_user(user.id, user.username)
    
    status_text = "⭐ **PREMIUM USER**" if u_data["is_premium"] else "🆓 **FREE USER**"
    
    welcome_text = (
        f"👋 Hello **{user.first_name}**!\n\n"
        f"I am a **24/7 Universal Video & Audio Downloader Bot By Wai Yan Phyo**.\n"
        f"Send me any video URL from YouTube, Instagram, TikTok, Twitter/X, Facebook, Reddit, etc.\n\n"
        f"📊 **Your Status**: {status_text}\n"
    )
    
    if not u_data["is_premium"]:
        welcome_text += (
            f"⚡ Daily Free Download Limit: `{u_data['daily_downloads']}/{FREE_DAILY_LIMIT}`\n"
            f"🎬 Maximum Resolution: `{MAX_FREE_RESOLUTION}p`\n\n"
            f"💎 Want unlimited downloads & 1080p+ Full HD? Type /premium to upgrade!"
        )
    else:
        welcome_text += f"📅 Premium Expiry: `{u_data['premium_expiry']} UTC`\n⚡ Unlimited Downloads & 1080p+ Unlocked!"

    await update.message.reply_text(welcome_text, parse_mode="Markdown")

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    help_text = (
        "📖 **How to use this bot:**\n\n"
        "1️⃣ Simply paste any video link in this chat.\n"
        "2️⃣ Choose your desired video resolution or MP3 Audio format.\n"
        "3️⃣ Wait a few seconds while I fetch and upload your file!\n\n"
        "🌐 **Supported Sites:** YouTube, Instagram, TikTok (no watermark), Twitter, Facebook, Pinterest, Reddit, Vimeo, SoundCloud & 1000+ more.\n\n"
        "📌 **Commands:**\n"
        "/start - Check bot status & user info\n"
        "/myplan - Check your subscription details\n"
        "/premium - Information on upgrading to Premium"
    )
    await update.message.reply_text(help_text, parse_mode="Markdown")

async def myplan_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    u_data = get_user(user.id, user.username)
    
    if u_data["is_premium"]:
        msg = (
            "🌟 **YOUR PLAN: PREMIUM ACCESS**\n"
            "-----------------------------\n"
            "✅ Unlimited daily downloads\n"
            "✅ Up to 4K / 1080p Full HD Video\n"
            "✅ High Speed MP3 Audio Extraction\n"
            f"📅 **Expires on:** `{u_data['premium_expiry']} UTC`"
        )
    else:
        remaining = max(0, FREE_DAILY_LIMIT - u_data['daily_downloads'])
        msg = (
            "🆓 **YOUR PLAN: FREE TIER**\n"
            "-----------------------------\n"
            f"🔹 Daily limit: `{u_data['daily_downloads']}/{FREE_DAILY_LIMIT}` downloads used\n"
            f"🔹 Remaining today: `{remaining}`\n"
            f"🔹 Max video resolution: `{MAX_FREE_RESOLUTION}p`\n\n"
            "💡 Need higher quality and unlimited downloads? Use /premium"
        )
    await update.message.reply_text(msg, parse_mode="Markdown")

async def premium_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    prem_text = (
        "👑 **UPGRADE TO PREMIUM** 👑\n\n"
        "Unlock full bot features:\n"
        "✨ **No Daily Download Limits**\n"
        "✨ **1080p, 2K & 4K Ultra HD Resolution Choice**\n"
        "✨ **Priority Downloader Speed**\n"
        "✨ **No Ads / Instant Processing**\n\n"
        "💳 **Pricing Plans:**\n"
        "• 1 Month: $5 / ₹250\n"
        "• Lifetime: $11 / ₹800\n\n"
        f"📲 Contact the Admin to buy Premium: [Admin Contact](tg://user?id={ADMIN_ID})"
    )
    await update.message.reply_text(prem_text, parse_mode="Markdown")

# --- ADMIN COMMANDS ---
async def admin_add_premium(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    try:
        target_id = int(context.args[0])
        days = int(context.args[1])
        set_premium(target_id, days)
        await update.message.reply_text(f"✅ User `{target_id}` granted Premium for `{days}` days!", parse_mode="Markdown")
    except Exception as e:
        await update.message.reply_text("❌ Usage: `/addpremium <user_id> <days>`", parse_mode="Markdown")

async def admin_remove_premium(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    try:
        target_id = int(context.args[0])
        remove_premium_db(target_id)
        await update.message.reply_text(f"✅ User `{target_id}` removed from Premium!", parse_mode="Markdown")
    except Exception as e:
        await update.message.reply_text("❌ Usage: `/removepremium <user_id>`", parse_mode="Markdown")

async def admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    total, premium = get_stats()
    msg = (
        "📊 **BOT DASHBOARD STATS**\n\n"
        f"👥 Total Users: `{total}`\n"
        f"⭐ Premium Users: `{premium}`\n"
        f"🆓 Free Users: `{total - premium}`"
    )
    await update.message.reply_text(msg, parse_mode="Markdown")

async def admin_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    text = " ".join(context.args)
    if not text:
        await update.message.reply_text("❌ Usage: `/broadcast <message>`")
        return
    
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT user_id FROM users")
    users = cursor.fetchall()
    conn.close()

    sent = 0
    failed = 0
    await update.message.reply_text(f"📢 Starting broadcast to `{len(users)}` users...")

    for row in users:
        try:
            await context.bot.send_message(chat_id=row[0], text=text)
            sent += 1
            await asyncio.sleep(0.05) # Prevent hitting rate limits
        except Exception:
            failed += 1

    await update.message.reply_text(f"✅ Broadcast finished!\n\n📤 Sent: `{sent}`\n❌ Failed: `{failed}`", parse_mode="Markdown")

# --- LINK PROCESSOR & RESOLUTION MENU ---
async def process_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    url = update.message.text.strip()

    if not is_valid_url(url):
        return

    u_data = get_user(user.id, user.username)

    # Check daily limit for free users
    if not u_data["is_premium"] and u_data["daily_downloads"] >= FREE_DAILY_LIMIT:
        await update.message.reply_text(
            f"⚠️ **Daily Limit Reached!**\n\nFree users are allowed `{FREE_DAILY_LIMIT}` downloads per day.\n"
            "Upgrade to **Premium** for unlimited downloads!",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⭐ Upgrade to Premium", callback_data="buy_premium")]
            ]),
            parse_mode="Markdown"
        )
        return

    status_msg = await update.message.reply_text("🔎 *Analyzing URL and extracting available formats...*", parse_mode="Markdown")

    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'extract_flat': False
    }

    loop = asyncio.get_running_loop()

    def fetch_info():
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            return ydl.extract_info(url, download=False)

    try:
        info = await loop.run_in_executor(None, fetch_info)
    except Exception as e:
        logger.error(f"Error extracting info: {e}")
        await status_msg.edit_text("❌ **Failed to fetch video details.** Please make sure the URL is valid and public.")
        return

    title = info.get('title', 'Video')
    duration = info.get('duration', 0)
    duration_str = time.strftime('%H:%M:%S', time.gmtime(duration)) if duration else "Unknown"

    cache_key = f"{user.id}_{int(time.time())}"
    URL_CACHE[cache_key] = {"url": url, "title": title}

    # Build resolution buttons
    keyboard = []

    # Format choices based on availability
    res_list = [
        ("🎬 1080p Full HD", "1080", True), # Format (Label, height_str, is_premium_required)
        ("🎬 720p HD", "720", False),
        ("🎬 480p SD", "480", False),
        ("🎬 360p Low", "360", False),
        ("🎵 Audio MP3 (High)", "mp3", False)
    ]

    for label, res, is_prem_req in res_list:
        # Tag premium features visually
        if is_prem_req and not u_data["is_premium"]:
            button_text = f"{label} 🔒 (Premium)"
            cb_data = f"download|{cache_key}|{res}|locked"
        else:
            button_text = label
            cb_data = f"download|{cache_key}|{res}|ok"

        keyboard.append([InlineKeyboardButton(button_text, callback_data=cb_data)])

    reply_markup = InlineKeyboardMarkup(keyboard)

    msg_text = (
        f"📹 **Title:** `{title}`\n"
        f"⏱️ **Duration:** `{duration_str}`\n\n"
        f"👇 **Select Video Quality or Audio Format:**"
    )

    await status_msg.edit_text(msg_text, reply_markup=reply_markup, parse_mode="Markdown")

# --- CALLBACK QUERY HANDLER (DOWNLOAD & CONVERT) ---
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    data = query.data.split("|")
    action = data[0]

    if action == "buy_premium":
        await premium_command(update, context)
        return

    if action == "download":
        cache_key = data[1]
        quality = data[2]
        lock_status = data[3]

        user = query.from_user
        u_data = get_user(user.id, user.username)

        if lock_status == "locked":
            await query.message.reply_text(
                "🔒 **1080p quality is reserved for Premium Users!**\n\nUpgrade today to unlock 1080p/4K resolution.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⭐ Get Premium", callback_data="buy_premium")]]),
                parse_mode="Markdown"
            )
            return

        cache_data = URL_CACHE.get(cache_key)
        if not cache_data:
            await query.message.edit_text("❌ Session expired. Please paste your video link again.")
            return

        url = cache_data["url"]
        title = cache_data["title"]

        await query.message.edit_text(f"⏳ **Downloading `{quality}` video...**\nPlease wait a moment.", parse_mode="Markdown")

        out_template = f"downloads/{user.id}_{int(time.time())}.%(ext)s"
        os.makedirs("downloads", exist_ok=True)

        if quality == "mp3":
            ydl_opts = {
                'format': 'bestaudio/best',
                'outtmpl': out_template,
                'postprocessors': [{
                    'key': 'FFmpegExtractAudio',
                    'preferredcodec': 'mp3',
                    'preferredquality': '192',
                }],
                'quiet': True
            }
            is_audio = True
        else:
            # Download video with specific resolution cap or fallback
            ydl_opts = {
                'format': f'bestvideo[height<={quality}][ext=mp4]+bestaudio[ext=m4a]/best[height<={quality}][ext=mp4]/best',
                'outtmpl': out_template,
                'merge_output_format': 'mp4',
                'quiet': True
            }
            is_audio = False

        loop = asyncio.get_running_loop()

        def do_download():
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info_dict = ydl.extract_info(url, download=True)
                file_path = ydl.prepare_filename(info_dict)
                if is_audio:
                    file_path = os.path.splitext(file_path)[0] + ".mp3"
                return file_path

        try:
            downloaded_file = await loop.run_in_executor(None, do_download)
        except Exception as e:
            logger.error(f"Download Error: {e}")
            await query.message.edit_text("❌ **Download Failed!** The file might be too large or the source blocked automated requests.")
            return

        # Check Telegram Bot API 50MB Upload Limit
        if os.path.exists(downloaded_file):
            file_size_mb = os.path.getsize(downloaded_file) / (1024 * 1024)
            if file_size_mb > 50:
                await query.message.edit_text(
                    f"⚠️ **File Too Large ({file_size_mb:.1f} MB)**\n\nTelegram Bot API restricts automated bot uploads to 50 MB max."
                )
                os.remove(downloaded_file)
                return

            await query.message.edit_text("📤 **Uploading to Telegram...**")

            try:
                with open(downloaded_file, 'rb') as file_to_send:
                    caption = f"🎬 **{title}**\n\n⚡ Downloaded via @{(await context.bot.get_me()).username}"
                    if is_audio:
                        await context.bot.send_audio(chat_id=user.id, audio=file_to_send, caption=caption, parse_mode="Markdown")
                    else:
                        await context.bot.send_video(chat_id=user.id, video=file_to_send, caption=caption, parse_mode="Markdown")

                # Increment user download counter
                increment_user_download(user.id)
                await query.message.delete()

            except Exception as e:
                logger.error(f"Upload Error: {e}")
                await query.message.edit_text("❌ Failed to upload file to Telegram.")
            finally:
                if os.path.exists(downloaded_file):
                    os.remove(downloaded_file)
        else:
            await query.message.edit_text("❌ File not found after downloading.")

# --- MAIN BOT INITIALIZATION ---
def main():
    init_db()

    # Start Keep-Alive Web Server Thread
    server_thread = Thread(target=run_web_server)
    server_thread.daemon = True
    server_thread.start()
    logger.info("Web Server Started for 24/7 Hosting Health Checks.")

    # Telegram Application Setup
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    # User Commands
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("myplan", myplan_command))
    app.add_handler(CommandHandler("premium", premium_command))

    # Admin Commands
    app.add_handler(CommandHandler("addpremium", admin_add_premium))
    app.add_handler(CommandHandler("removepremium", admin_remove_premium))
    app.add_handler(CommandHandler("stats", admin_stats))
    app.add_handler(CommandHandler("broadcast", admin_broadcast))

    # Callback Queries & Message Handlers
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, process_link))

    logger.info("Bot is running...")
    app.run_polling()

if __name__ == "__main__":
    main()
