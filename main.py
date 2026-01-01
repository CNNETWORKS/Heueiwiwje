#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Video Hub Bot - main.py
Deploy-ready Pyrogram bot (bot token mode) with Flask keep-alive for Render.com

Environment variables required:
- BOT_TOKEN       -> Telegram bot token
- API_ID          -> Telegram API ID
- API_HASH        -> Telegram API Hash
Optional:
- ADMIN_ID        -> Admin numeric Telegram user id (default: 7271198694)
- DATA_FILE       -> Path to JSON datastore (default: bot_data.json)
- SOURCE_CHANNEL  -> Source private channel ID (default: -1003604209221)
- FORCE_CHANNEL   -> Force-join channel username (default: cnnetworkofficial)
- FLASK_PORT      -> Port for Flask keep-alive (default: 5000)
"""

import os
import json
import random
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, Any

from flask import Flask, jsonify
import pytz
from pyrogram import Client, filters
from pyrogram.types import (
    Message,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
)

# ----------------------------
# Configuration
# ----------------------------
BOT_TOKEN = os.environ.get("BOT_TOKEN")
API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH")
ADMIN_ID = int(os.environ.get("ADMIN_ID", "7271198694"))
DATA_FILE = os.environ.get("DATA_FILE", "bot_data.json")
SOURCE_CHANNEL = int(os.environ.get("SOURCE_CHANNEL", "-1003604209221"))
FORCE_CHANNEL = os.environ.get("FORCE_CHANNEL", "cnnetworkofficial")  # without @
FLASK_PORT = int(os.environ.get("FLASK_PORT", "5000"))

if not BOT_TOKEN or not API_ID or not API_HASH:
    raise SystemExit("BOT_TOKEN, API_ID and API_HASH environment variables are required.")

# Timezone and reset
IST = pytz.timezone("Asia/Kolkata")
DAILY_RESET_HOUR = 0  # 00:00 IST

# Limits and plans
FREE_DAILY_LIMIT = 5
PREMIUM_PLANS = {
    "silver": {"name": "Silver", "daily_limit": 30, "price": "₹69", "credits_required": 15},
    "gold": {"name": "Gold", "daily_limit": 50, "price": "₹149", "credits_required": 25},
    "platinum": {"name": "Platinum", "daily_limit": float("inf"), "price": "₹499", "credits_required": 40},
}
CREDIT_VIDEOS = 2  # each credit grants 2 extra videos

BOT_USERNAME = "Video_hub_xbot"  # used in referral links
FORCE_JOIN_TEXT = "🔒 Join our channel to use this bot"

# ----------------------------
# Persistence (JSON)
# ----------------------------
lock = threading.RLock()


def load_data(path: str) -> Dict[str, Any]:
    if not os.path.exists(path):
        base = {
            "users": {},  # user_id -> user data
            "referrals": {},  # referrer_id -> list of referred user_ids
            "messages_cache": [],  # cached message ids from source channel
            "last_cache_update": None,
            "feedbacks": [],  # list of feedback dicts
        }
        save_data(path, base)
        return base
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_data(path: str, data: Dict[str, Any]) -> None:
    with lock:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)


data = load_data(DATA_FILE)


# ----------------------------
# Helpers for user data
# ----------------------------
def ensure_user(uid: int) -> Dict[str, Any]:
    uid_str = str(uid)
    if uid_str not in data["users"]:
        data["users"][uid_str] = {
            "joined": datetime.now(IST).strftime("%d-%m-%Y"),
            "credits": 0,
            "referrals": 0,
            "referred_by": None,
            "videos_today": 0,
            "last_reset": datetime.now(IST).strftime("%Y-%m-%d"),
            "premium": {"active": False, "plan": None, "expires_at": None},
            "seen_videos": [],  # list of message ids
            "favorites": [],  # list of {"chat_id": id, "message_id": id}
            "notifications": {
                "referral": True,
                "auto_upgrade": True,
                "daily_reset": True,
                "credit_usage": True,
            },
        }
        save_data(DATA_FILE, data)
    return data["users"][uid_str]


def is_premium_active(user: Dict[str, Any]) -> bool:
    prem = user.get("premium", {})
    if not prem.get("active"):
        return False
    expires = prem.get("expires_at")
    if not expires:
        return False
    try:
        expires_dt = datetime.fromisoformat(expires)
        return datetime.now(timezone.utc) < expires_dt.replace(tzinfo=timezone.utc)
    except Exception:
        return False


def get_daily_limit(user: Dict[str, Any]) -> int:
    if is_premium_active(user):
        plan = user["premium"]["plan"]
        p = PREMIUM_PLANS.get(plan)
        if p:
            limit = p["daily_limit"]
            return int(limit) if limit != float("inf") else 10**9
    return FREE_DAILY_LIMIT


def add_credits(uid: int, amount: int):
    u = ensure_user(uid)
    u["credits"] = int(u.get("credits", 0)) + int(amount)
    save_data(DATA_FILE, data)
    # check auto-upgrade
    check_auto_upgrade(uid)


def check_auto_upgrade(uid: int):
    u = ensure_user(uid)
    credits = int(u.get("credits", 0))
    # Determine highest plan affordable
    chosen = None
    for key in ["platinum", "gold", "silver"]:
        req = PREMIUM_PLANS[key]["credits_required"]
        if credits >= req:
            chosen = key
            break
    if chosen:
        req = PREMIUM_PLANS[chosen]["credits_required"]
        u["credits"] = credits - req
        u["premium"] = {
            "active": True,
            "plan": chosen,
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
        }
        save_data(DATA_FILE, data)
        # notify user if allowed
        try:
            if u.get("notifications", {}).get("auto_upgrade", True):
                bot.send_message(
                    int(list(data["users"].keys())[list(data["users"].values()).index(u)]),
                    f"🚀 AUTO-UPGRADED TO {chosen.upper()} PREMIUM!\n\nEnjoy higher limits for 7 days!",
                )
        except Exception:
            pass


# ----------------------------
# Pyrogram client and Flask
# ----------------------------
app = Flask(__name__)
bot = Client("video_hub_bot", api_id=API_ID, api_hash=API_HASH, bot_token=BOT_TOKEN)

# Admin session state for interactive admin flows
admin_sessions: Dict[int, Dict[str, Any]] = {}


# ----------------------------
# Keyboards and messages
# ----------------------------
def main_menu(is_admin: bool = False):
    buttons = [
        [KeyboardButton("🎬 Get Video")],
        [KeyboardButton("👤 Profile"), KeyboardButton("🤝 Refer & Earn")],
        [KeyboardButton("💎 Premium"), KeyboardButton("🏆 Leaderboard")],
        [KeyboardButton("🔔 Notifications"), KeyboardButton("❓ Help")],
        [KeyboardButton("📢 About Bot"), KeyboardButton("🗣 Feedback")],
        [KeyboardButton("🌐 Language")],
    ]
    if is_admin:
        buttons.append([KeyboardButton("🛠 Admin Panel")])
    return ReplyKeyboardMarkup(buttons, resize_keyboard=True)


def join_markup():
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📢 Join Channel", url=f"https://t.me/{FORCE_CHANNEL}"),
                InlineKeyboardButton("🔄 Refresh", callback_data="refresh"),
            ]
        ]
    )


def after_limit_markup(uid: int):
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🤝 Refer & Earn", callback_data="refer"),
                InlineKeyboardButton("💎 Premium", callback_data="premium"),
            ]
        ]
    )


def admin_panel_markup():
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("➕ Add Premium", callback_data="admin:addpremium"),
                InlineKeyboardButton("➖ Remove Premium", callback_data="admin:removepremium"),
            ],
            [
                InlineKeyboardButton("➕ Add Credits", callback_data="admin:addcredits"),
                InlineKeyboardButton("📣 Broadcast", callback_data="admin:broadcast"),
            ],
            [
                InlineKeyboardButton("📊 Stats", callback_data="admin:stats"),
                InlineKeyboardButton("🏆 Leaderboard", callback_data="admin:leaderboard"),
            ],
            [
                InlineKeyboardButton("🔎 User Info", callback_data="admin:userinfo"),
                InlineKeyboardButton("✉️ View Feedback", callback_data="admin:viewfeedback"),
            ],
        ]
    )


# ----------------------------
# Force-join check helper
# ----------------------------
def is_member_of_force_channel(uid: int) -> bool:
    try:
        member = bot.get_chat_member(FORCE_CHANNEL, uid)
        return member.status in ("creator", "administrator", "member", "restricted")
    except Exception:
        return False


# ----------------------------
# Source channel messages cache
# ----------------------------
def refresh_messages_cache(limit: int = 500):
    vids = []
    try:
        for m in bot.get_chat_history(SOURCE_CHANNEL, limit=limit):
            if m.video or (m.document and getattr(m.document, "mime_type", "").startswith("video")):
                vids.append(int(m.message_id))
    except Exception:
        try:
            for m in bot.get_history(SOURCE_CHANNEL, limit=limit):
                if m.video or (m.document and getattr(m.document, "mime_type", "").startswith("video")):
                    vids.append(int(m.message_id))
        except Exception:
            vids = []
    data["messages_cache"] = vids
    data["last_cache_update"] = datetime.now(IST).isoformat()
    save_data(DATA_FILE, data)
    return vids


def get_random_unseen(uid: int):
    u = ensure_user(uid)
    seen = set(u.get("seen_videos", []))
    vids = data.get("messages_cache") or []
    if not vids:
        vids = refresh_messages_cache(limit=500)
    random.shuffle(vids)
    for mid in vids:
        if int(mid) not in seen:
            return int(mid)
    return None


# ----------------------------
# /start handler with referral anti-fake
# ----------------------------
@bot.on_message(filters.command("start") & filters.private)
def start_handler(client: Client, message: Message):
    uid = message.from_user.id
    # Determine if this is a new user (before ensure_user)
    is_new = str(uid) not in data.get("users", {})
    parts = message.text.split(maxsplit=1)
    ref_payload = None
    if len(parts) > 1:
        ref_payload = parts[1].strip()
    # Referral handling only if payload present and user is new
    if ref_payload and is_new:
        try:
            referrer = int(ref_payload)
            if referrer != uid:
                # We'll only award after confirming the new user has joined the force channel.
                # So we'll store a temp pending referral in memory (or process immediately if already joined).
                pass
            else:
                referrer = None
        except Exception:
            referrer = None
    else:
        referrer = None

    # If user hasn't joined force channel, prompt to join
    if not is_member_of_force_channel(uid):
        message.reply(FORCE_JOIN_TEXT, reply_markup=join_markup())
        # If referral present and new, postpone awarding until they join. We'll not persist pending referrals to keep JSON simple.
        # User can press Refresh after joining; refresh callback will re-run start flow (user should /start again).
        return

    # Ensure user entry exists now (they have joined)
    user = ensure_user(uid)

    # If referral present and user is new and not self-referral and not previously counted
    if referrer and is_new:
        ref_str = str(referrer)
        if ref_str in data["users"]:
            # Do not count if user already referred before (shouldn't happen for is_new)
            pass
        else:
            # award credit to referrer only if referrer exists in data; if not, still ensure_user for referrer
            ensure_user(referrer)
        if user.get("referred_by") is None and referrer != uid:
            # final anti-fake: ensure the new user joined force channel (already true)
            data["users"][str(referrer)]["credits"] = int(data["users"][str(referrer)].get("credits", 0)) + 1
            data["users"][str(referrer)]["referrals"] = int(data["users"][str(referrer)].get("referrals", 0)) + 1
            user["referred_by"] = referrer
            data.setdefault("referrals", {})
            data["referrals"].setdefault(str(referrer), [])
            if str(uid) not in data["referrals"][str(referrer)]:
                data["referrals"][str(referrer)].append(str(uid))
            save_data(DATA_FILE, data)
            # auto-upgrade check
            check_auto_upgrade(referrer)
            # notify referrer
            try:
                client.send_message(referrer, "🎉 You got a new referral! +1 Credit has been added to your account.")
            except Exception:
                pass

    # Send exact welcome message if joined
    first = message.from_user.first_name or ""
    welcome = (
        f"👋 Welcome {first} to VIDEO HUB BOT!\n\n"
        "🎬 VIDEO HUB is your private & protected video entertainment platform on Telegram.\n\n"
        "We deliver high-quality, exclusive videos randomly – no repeats for you!\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "✨ WHAT YOU GET\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "▶️ Free Users:\n"
        "• 🎥 5 videos per day\n"
        "• ⏰ Daily reset at 12:00 AM IST\n\n"
        "▶️ Premium Users:\n"
        "• 🥈 Silver – 30 videos/day\n"
        "• 🥇 Gold – 50 videos/day\n"
        "• 👑 Platinum – Unlimited videos\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🤝 REFER & EARN\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "• 1 Referral = 1 Credit\n"
        "• 1 Credit = 2 Extra Videos (after daily limit)\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🚀 AUTO UPGRADE SYSTEM\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🥈 Silver → 15 Credits (7 days)\n"
        "🥇 Gold → 25 Credits (7 days)\n"
        "👑 Platinum → 40 Credits (7 days)\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "👨‍💻 Owned & Managed by @jioxt\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Tap 🎬 Get Video to start watching! 🍿"
    )
    is_admin = (uid == ADMIN_ID)
    message.reply(welcome, reply_markup=main_menu(is_admin=is_admin))


# Callback: Refresh join status
@bot.on_callback_query(filters.regex("^refresh$"))
def cb_refresh(client: Client, callback_query):
    uid = callback_query.from_user.id
    if is_member_of_force_channel(uid):
        callback_query.answer("Thank you for joining!")
        # Re-run /start logic to show welcome
        try:
            start_handler(client, callback_query.message)
        except Exception:
            pass
    else:
        callback_query.answer("Please join the channel first.", show_alert=True)


# ----------------------------
# Main menu and text handlers
# ----------------------------
@bot.on_message(filters.private & filters.text)
def menu_handler(client: Client, message: Message):
    uid = message.from_user.id
    text = message.text.strip()
    # If admin in interactive session, handle admin session first
    if uid == ADMIN_ID and uid in admin_sessions:
        session = admin_sessions[uid]
        action = session.get("action")
        # Cancel
        if text == "/cancel":
            admin_sessions.pop(uid, None)
            message.reply("Admin action cancelled.")
            return
        # Handle specific admin interactive actions
        if action == "broadcast":
            # broadcast text to all users
            msg = text
            users = list(data.get("users", {}).keys())
            sent = 0
            for ustr in users:
                try:
                    client.send_message(int(ustr), msg)
                    sent += 1
                    time.sleep(0.03)
                except Exception:
                    continue
            admin_sessions.pop(uid, None)
            message.reply(f"Broadcast sent to ~{sent} users.")
            return
        if action == "addcredits":
            parts = text.split()
            if len(parts) >= 2:
                try:
                    targ = int(parts[0])
                    amt = int(parts[1])
                    add_credits(targ, amt)
                    admin_sessions.pop(uid, None)
                    message.reply(f"Added {amt} credits to {targ}.")
                except Exception:
                    message.reply("Invalid input. Use: user_id amount")
            else:
                message.reply("Invalid input. Use: user_id amount")
            return
        if action == "addpremium":
            parts = text.split()
            if len(parts) >= 3:
                try:
                    targ = int(parts[0])
                    plan = parts[1].lower()
                    days = int(parts[2])
                    if plan not in PREMIUM_PLANS:
                        message.reply("Unknown plan. Use: silver/gold/platinum")
                        return
                    u = ensure_user(targ)
                    u["premium"] = {
                        "active": True,
                        "plan": plan,
                        "expires_at": (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(),
                    }
                    save_data(DATA_FILE, data)
                    admin_sessions.pop(uid, None)
                    message.reply(f"Added premium {plan} to {targ} for {days} days.")
                except Exception:
                    message.reply("Invalid input. Use: user_id plan days")
            else:
                message.reply("Invalid input. Use: user_id plan days")
            return
        if action == "removepremium":
            parts = text.split()
            if len(parts) >= 1:
                try:
                    targ = int(parts[0])
                    u = ensure_user(targ)
                    u["premium"] = {"active": False, "plan": None, "expires_at": None}
                    save_data(DATA_FILE, data)
                    admin_sessions.pop(uid, None)
                    message.reply(f"Removed premium from {targ}.")
                except Exception:
                    message.reply("Invalid input. Use: user_id")
            else:
                message.reply("Invalid input. Use: user_id")
            return
        if action == "userinfo":
            parts = text.split()
            if len(parts) >= 1:
                try:
                    targ = int(parts[0])
                    u = data.get("users", {}).get(str(targ))
                    if not u:
                        message.reply("User not found.")
                    else:
                        message.reply(json.dumps(u, indent=2, ensure_ascii=False))
                    admin_sessions.pop(uid, None)
                except Exception:
                    message.reply("Invalid input. Use: user_id")
            else:
                message.reply("Invalid input. Use: user_id")
            return

    # Normal user flows
    # Force join check
    if not is_member_of_force_channel(uid):
        message.reply(FORCE_JOIN_TEXT, reply_markup=join_markup())
        return

    if text == "🎬 Get Video":
        send_video_flow(client, message)
    elif text == "👤 Profile":
        send_profile(client, message)
    elif text == "🤝 Refer & Earn":
        show_refer(client, message)
    elif text == "💎 Premium":
        show_premium(client, message)
    elif text == "🏆 Leaderboard":
        show_leaderboard(client, message)
    elif text == "🔔 Notifications":
        show_notifications_menu(client, message)
    elif text == "❓ Help":
        send_help(client, message)
    elif text == "📢 About Bot":
        send_about(client, message)
    elif text == "🗣 Feedback":
        message.reply("To send feedback, use /feedback [your message].")
    elif text == "🌐 Language":
        message.reply("Language options are not implemented. Default: English.")
    elif text == "🛠 Admin Panel" and uid == ADMIN_ID:
        message.reply("Admin Panel:", reply_markup=admin_panel_markup())
    else:
        message.reply("Unknown command. Use the main menu buttons.", reply_markup=main_menu(is_admin=(uid == ADMIN_ID)))


# ----------------------------
# Send Video flow
# ----------------------------
def send_video_flow(client: Client, message: Message):
    uid = message.from_user.id
    u = ensure_user(uid)
    # daily reset check
    today = datetime.now(IST).strftime("%Y-%m-%d")
    if u.get("last_reset") != today:
        u["videos_today"] = 0
        u["last_reset"] = today
        save_data(DATA_FILE, data)

    limit = get_daily_limit(u)
    used = int(u.get("videos_today", 0))

    if used < limit:
        mid = get_random_unseen(uid)
        if not mid:
            message.reply("No new videos available for you right now. Please check back later.")
            return
        try:
            client.copy_message(chat_id=uid, from_chat_id=SOURCE_CHANNEL, message_id=mid, protect_content=True)
            u["seen_videos"].append(int(mid))
            u["videos_today"] = used + 1
            save_data(DATA_FILE, data)
        except Exception:
            message.reply("Failed to fetch video. Please try again later.")
    else:
        # check credits
        credits = int(u.get("credits", 0))
        if credits > 0:
            # consume one credit => grants CREDIT_VIDEOS; we give one video now and decrement credit by 1
            u["credits"] = credits - 1
            save_data(DATA_FILE, data)
            mid = get_random_unseen(uid)
            if not mid:
                message.reply("No new videos available for you right now. Please check back later.")
                return
            try:
                client.copy_message(chat_id=uid, from_chat_id=SOURCE_CHANNEL, message_id=mid, protect_content=True)
                u["seen_videos"].append(int(mid))
                u["videos_today"] = used + 1
                save_data(DATA_FILE, data)
                # notify remaining extra videos (credits_left * CREDIT_VIDEOS)
                remaining_extra = max(0, (credits - 1) * CREDIT_VIDEOS)
                message.reply(f"Used 1 credit. Extra videos left from credits: {remaining_extra}", reply_markup=after_limit_markup(uid))
            except Exception:
                message.reply("Failed to fetch video. Please try again later.")
        else:
            # No credits left: send exact message as spec
            text = (
                "🚫 DAILY LIMIT REACHED\n\n"
                "• Free limit: 5 videos/day\n"
                "• Reset: 12:00 AM IST\n\n"
                "🎁 1 Referral = 1 Credit = 2 Videos\n\n"
                "Your Referral Link:\n"
                f"https://t.me/{BOT_USERNAME}?start={uid}"
            )
            message.reply(text, reply_markup=after_limit_markup(uid))


# ----------------------------
# Profile, Refer, Premium, Leaderboard, Notifications, Help, About
# ----------------------------
def send_profile(client: Client, message: Message):
    uid = message.from_user.id
    u = ensure_user(uid)
    videos_today = u.get("videos_today", 0)
    credits = u.get("credits", 0)
    referrals = u.get("referrals", 0)
    favorites = len(u.get("favorites", []))
    joined = u.get("joined", "N/A")
    premium_active = is_premium_active(u)
    premium_text = "Yes" if premium_active else "No"
    if premium_active:
        expires = u.get("premium", {}).get("expires_at")
        if expires:
            premium_text += f" (expires: {expires})"
    notifications_on = any(u.get("notifications", {}).values())
    notif_text = "ON" if notifications_on else "OFF"

    text = (
        "👤 YOUR PROFILE\n\n"
        f"Videos Today: {videos_today}\n"
        f"Credits: {credits} (🎥 {credits * CREDIT_VIDEOS} extra videos)\n"
        f"Referrals: {referrals}\n"
        f"Premium: {premium_text}\n"
        f"Favorites: {favorites}\n"
        f"Joined: {joined}\n"
        f"Notifications: {notif_text}"
    )
    message.reply(text, reply_markup=main_menu(is_admin=(uid == ADMIN_ID)))


def show_refer(client: Client, message: Message):
    uid = message.from_user.id
    u = ensure_user(uid)
    credits = u.get("credits", 0)
    text = (
        "🤝 REFER & EARN\n\n"
        "• 1 Referral = 1 Credit = 2 Extra Videos\n\n"
        "AUTO-UPGRADE TARGETS:\n"
        "🥈 Silver – 15\n"
        "🥇 Gold – 25\n"
        "👑 Platinum – 40\n\n"
        f"Your Referral Link:\nhttps://t.me/{BOT_USERNAME}?start={uid}\n\n"
        f"Credits: {credits}"
    )
    message.reply(text, reply_markup=main_menu(is_admin=(uid == ADMIN_ID)))


def show_premium(client: Client, message: Message):
    lines = ["💎 PREMIUM\n"]
    for k, v in PREMIUM_PLANS.items():
        lines.append(f"• {v['name']} – {v['price']} (7 days)")
    lines.append("\nContact @jioxt")
    message.reply("\n".join(lines), reply_markup=main_menu(is_admin=(message.from_user.id == ADMIN_ID)))


def show_leaderboard(client: Client, message: Message):
    users = data.get("users", {})
    leaderboard = sorted(
        [(int(uid), int(u.get("referrals", 0))) for uid, u in users.items()],
        key=lambda x: x[1],
        reverse=True,
    )
    top = leaderboard[:10]
    lines = []
    for idx, (uid, cnt) in enumerate(top, start=1):
        try:
            user = client.get_users(uid)
            name = user.first_name or str(uid)
        except Exception:
            name = str(uid)
        lines.append(f"{idx}. {name} — {cnt}")
    # determine rank
    rank = "Unranked"
    for i, (u_id, _) in enumerate(leaderboard):
        if u_id == message.from_user.id:
            rank = i + 1
            break
    text = "🏆 LEADERBOARD\n\n"
    text += ("\n".join(lines) if lines else "No referrers yet.")
    text += f"\n\nYour Rank: {rank}"
    message.reply(text, reply_markup=main_menu(is_admin=(message.from_user.id == ADMIN_ID)))


def show_notifications_menu(client: Client, message: Message):
    uid = message.from_user.id
    u = ensure_user(uid)
    notif = u.get("notifications", {})
    text = (
        "🔔 NOTIFICATIONS\n\n"
        f"1. Referral: {'ON' if notif.get('referral') else 'OFF'}\n"
        f"2. Auto-upgrade: {'ON' if notif.get('auto_upgrade') else 'OFF'}\n"
        f"3. Daily reset: {'ON' if notif.get('daily_reset') else 'OFF'}\n"
        f"4. Credit usage: {'ON' if notif.get('credit_usage') else 'OFF'}\n\n"
        "To toggle, send: /togglenotif [number]\nExample: /togglenotif 1"
    )
    message.reply(text)


def send_help(client: Client, message: Message):
    text = (
        "Help:\n"
        "• Use 🎬 Get Video to receive videos.\n"
        "• Use Refer & Earn to get credits.\n"
        "• /favorite [video_id] to save a video to favorites.\n"
        "• /rewatch [video_id] to rewatch a favorite.\n"
        "• /feedback [your message] to send feedback to admin."
    )
    message.reply(text)


def send_about(client: Client, message: Message):
    message.reply("Video Hub Bot - private video distribution bot. Managed by @jioxt.")


# ----------------------------
# Toggle notifications command
# ----------------------------
@bot.on_message(filters.command("togglenotif") & filters.private)
def toggle_notif_cmd(client: Client, message: Message):
    uid = message.from_user.id
    parts = message.text.split()
    if len(parts) < 2:
        message.reply("Usage: /togglenotif [number]")
        return
    try:
        num = int(parts[1])
        mapping = {1: "referral", 2: "auto_upgrade", 3: "daily_reset", 4: "credit_usage"}
        key = mapping.get(num)
        if not key:
            message.reply("Invalid number. Use 1-4.")
            return
        u = ensure_user(uid)
        current = u.get("notifications", {}).get(key, True)
        u["notifications"][key] = not current
        save_data(DATA_FILE, data)
        message.reply(f"{key.replace('_', ' ').title()} notifications set to {'ON' if not current else 'OFF'}.")
    except Exception:
        message.reply("Error toggling notification.")


# ----------------------------
# Favorites and rewatch
# ----------------------------
@bot.on_message(filters.command("favorite") & filters.private)
def favorite_cmd(client: Client, message: Message):
    uid = message.from_user.id
    parts = message.text.split()
    if len(parts) < 2:
        message.reply("Usage: /favorite [video_id]")
        return
    try:
        vid = int(parts[1])
        u = ensure_user(uid)
        u["favorites"].append({"chat_id": SOURCE_CHANNEL, "message_id": vid})
        save_data(DATA_FILE, data)
        message.reply("Added to favorites.")
    except Exception:
        message.reply("Invalid video id.")


@bot.on_message(filters.command("rewatch") & filters.private)
def rewatch_cmd(client: Client, message: Message):
    uid = message.from_user.id
    parts = message.text.split()
    if len(parts) < 2:
        message.reply("Usage: /rewatch [video_id]")
        return
    try:
        vid = int(parts[1])
        client.copy_message(chat_id=uid, from_chat_id=SOURCE_CHANNEL, message_id=vid, protect_content=True)
    except Exception:
        message.reply("Failed to rewatch. Video may not exist or is not accessible.")


# ----------------------------
# Feedback
# ----------------------------
@bot.on_message(filters.command("feedback") & filters.private)
def feedback_cmd(client: Client, message: Message):
    uid = message.from_user.id
    text = message.text.partition(" ")[2].strip()
    if not text:
        message.reply("Usage: /feedback [your message]")
        return
    fb = {
        "user_id": uid,
        "username": message.from_user.username,
        "text": text,
        "timestamp": datetime.now(IST).isoformat(),
    }
    data.setdefault("feedbacks", []).append(fb)
    save_data(DATA_FILE, data)
    # forward to admin
    try:
        client.send_message(ADMIN_ID, f"Feedback from {message.from_user.mention}:\n\n{text}")
    except Exception:
        pass
    message.reply("Thanks for your feedback! It has been sent to the admin.")


# ----------------------------
# Admin callbacks and commands
# ----------------------------
@bot.on_callback_query(filters.regex(r"^admin:"))
def admin_callback(client: Client, callback_query):
    uid = callback_query.from_user.id
    if uid != ADMIN_ID:
        callback_query.answer("Unauthorized.", show_alert=True)
        return
    cmd = callback_query.data.split(":", 1)[1]
    if cmd == "addpremium":
        admin_sessions[uid] = {"action": "addpremium"}
        callback_query.message.reply("Send in chat: user_id plan days\nExample: 123456 silver 7\nSend /cancel to abort.")
    elif cmd == "removepremium":
        admin_sessions[uid] = {"action": "removepremium"}
        callback_query.message.reply("Send in chat: user_id\nExample: 123456\nSend /cancel to abort.")
    elif cmd == "addcredits":
        admin_sessions[uid] = {"action": "addcredits"}
        callback_query.message.reply("Send in chat: user_id amount\nExample: 123456 5\nSend /cancel to abort.")
    elif cmd == "broadcast":
        admin_sessions[uid] = {"action": "broadcast"}
        callback_query.message.reply("Send the broadcast message now. Send /cancel to abort.")
    elif cmd == "stats":
        users_count = len(data.get("users", {}))
        total_referrals = sum(int(u.get("referrals", 0)) for u in data.get("users", {}).values())
        callback_query.message.reply(f"Users: {users_count}\nTotal referrals: {total_referrals}")
    elif cmd == "leaderboard":
        show_leaderboard(client, callback_query.message)
    elif cmd == "userinfo":
        admin_sessions[uid] = {"action": "userinfo"}
        callback_query.message.reply("Send in chat: user_id\nExample: 123456\nSend /cancel to abort.")
    elif cmd == "viewfeedback":
        fbs = data.get("feedbacks", []) or []
        if not fbs:
            callback_query.message.reply("No feedbacks yet.")
        else:
            lines = []
            for fb in fbs[-50:]:
                lines.append(f"From: {fb.get('user_id')} at {fb.get('timestamp')}\n{fb.get('text')}\n---")
            callback_query.message.reply("\n".join(lines))
    callback_query.answer()


# Legacy admin text commands (also supported)
@bot.on_message(filters.command("addpremium") & filters.private)
def addpremium_legacy(client: Client, message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = message.text.split()
    if len(parts) < 4:
        message.reply("Usage: /addpremium user_id plan days")
        return
    try:
        uid = int(parts[1])
        plan = parts[2].lower()
        days = int(parts[3])
        if plan not in PREMIUM_PLANS:
            message.reply("Unknown plan.")
            return
        u = ensure_user(uid)
        u["premium"] = {
            "active": True,
            "plan": plan,
            "expires_at": (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(),
        }
        save_data(DATA_FILE, data)
        message.reply(f"Added premium {plan} to {uid} for {days} days.")
    except Exception:
        message.reply("Failed to add premium.")


@bot.on_message(filters.command("removepremium") & filters.private)
def removepremium_legacy(client: Client, message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = message.text.split()
    if len(parts) < 2:
        message.reply("Usage: /removepremium user_id")
        return
    try:
        uid = int(parts[1])
        u = ensure_user(uid)
        u["premium"] = {"active": False, "plan": None, "expires_at": None}
        save_data(DATA_FILE, data)
        message.reply(f"Removed premium from {uid}.")
    except Exception:
        message.reply("Failed to remove premium.")


@bot.on_message(filters.command("addcredits") & filters.private)
def addcredits_legacy(client: Client, message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = message.text.split()
    if len(parts) < 3:
        message.reply("Usage: /addcredits user_id amount")
        return
    try:
        uid = int(parts[1])
        amt = int(parts[2])
        add_credits(uid, amt)
        message.reply(f"Added {amt} credits to {uid}.")
    except Exception:
        message.reply("Failed to add credits.")


@bot.on_message(filters.command("broadcast") & filters.private)
def broadcast_legacy(client: Client, message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    text = message.text.partition(" ")[2].strip()
    if not text:
        message.reply("Usage: /broadcast message")
        return
    users = list(data.get("users", {}).keys())
    sent = 0
    for ustr in users:
        try:
            client.send_message(int(ustr), text)
            sent += 1
            time.sleep(0.03)
        except Exception:
            continue
    message.reply(f"Broadcast sent to ~{sent} users.")


@bot.on_message(filters.command("stats") & filters.private)
def stats_legacy(client: Client, message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    users_count = len(data.get("users", {}))
    total_referrals = sum(int(u.get("referrals", 0)) for u in data.get("users", {}).values())
    message.reply(f"Users: {users_count}\nTotal referrals: {total_referrals}")


@bot.on_message(filters.command("leaderboard") & filters.private)
def leaderboard_legacy(client: Client, message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    show_leaderboard(client, message)


@bot.on_message(filters.command("userinfo") & filters.private)
def userinfo_legacy(client: Client, message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    parts = message.text.split()
    if len(parts) < 2:
        message.reply("Usage: /userinfo user_id")
        return
    try:
        uid = int(parts[1])
        u = data.get("users", {}).get(str(uid))
        if not u:
            message.reply("User not found.")
            return
        message.reply(json.dumps(u, indent=2, ensure_ascii=False))
    except Exception:
        message.reply("Failed to fetch user.")


@bot.on_message(filters.command("viewfeedback") & filters.private)
def viewfeedback_legacy(client: Client, message: Message):
    if message.from_user.id != ADMIN_ID:
        return
    fbs = data.get("feedbacks", []) or []
    if not fbs:
        message.reply("No feedbacks yet.")
        return
    lines = []
    for fb in fbs[-50:]:
        lines.append(f"From: {fb.get('user_id')} at {fb.get('timestamp')}\n{fb.get('text')}\n---")
    message.reply("\n".join(lines))


# ----------------------------
# Daily reset worker (12:00 AM IST)
# ----------------------------
def seconds_until_midnight_ist():
    now = datetime.now(IST)
    tomorrow = (now + timedelta(days=1)).replace(hour=DAILY_RESET_HOUR, minute=0, second=0, microsecond=0)
    return (tomorrow - now).total_seconds()


def daily_reset_worker():
    while True:
        secs = seconds_until_midnight_ist()
        # Sleep until next IST midnight
        time.sleep(max(1, secs))
        # Reset videos_today for all users
        for uid_str, u in data.get("users", {}).items():
            u["videos_today"] = 0
            u["last_reset"] = datetime.now(IST).strftime("%Y-%m-%d")
        save_data(DATA_FILE, data)
        # send notifications to users who enabled daily_reset
        for uid_str, u in data.get("users", {}).items():
            try:
                if u.get("notifications", {}).get("daily_reset", True):
                    bot.send_message(
                        int(uid_str),
                        "🌙 DAILY RESET COMPLETE!\n\nYour daily limit refreshed.\nCredits unchanged.\nTap 🎬 Get Video to continue! 🍿",
                    )
            except Exception:
                continue
        # small sleep to avoid tight loop if something odd happens
        time.sleep(5)


# ----------------------------
# Background cache refresher
# ----------------------------
def cache_refresher_worker():
    while True:
        try:
            refresh_messages_cache(limit=500)
        except Exception:
            pass
        time.sleep(60 * 60)  # every hour


# ----------------------------
# Flask keep-alive
# ----------------------------
@app.route("/", methods=["GET"])
def index():
    return jsonify({"status": "ok", "bot": BOT_USERNAME})


# ----------------------------
# Startup
# ----------------------------
def start_background_workers():
    t1 = threading.Thread(target=daily_reset_worker, daemon=True)
    t1.start()
    t2 = threading.Thread(target=cache_refresher_worker, daemon=True)
    t2.start()


if __name__ == "__main__":
    # Start Flask (in background thread) for Render keep-alive
    flask_thread = threading.Thread(target=lambda: app.run(host="0.0.0.0", port=FLASK_PORT), daemon=True)
    flask_thread.start()

    # Start background workers
    start_background_workers()

    # Preload cache
    try:
        refresh_messages_cache(limit=500)
    except Exception:
        pass

    # Run bot
    bot.run()