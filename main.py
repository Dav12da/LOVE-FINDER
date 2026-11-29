import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Optional, Dict, Set, List
from collections import defaultdict

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters
from telegram.constants import ParseMode
import aiosqlite

BOT_TOKEN = os.getenv("BOT_TOKEN")
DB_PATH = "love_finder.db"

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logger = logging.getLogger("LoveFinder")

class UserState(Enum):
    IDLE = auto()
    SEARCHING = auto()
    CHATTING = auto()
    SETTING_GENDER = auto()
    SETTING_AGE = auto()
    SETTING_INTEREST = auto()

@dataclass
class UserProfile:
    user_id: int
    username: Optional[str] = None
    first_name: str = ""
    gender: Optional[str] = None
    age: Optional[int] = None
    interest: Optional[str] = None
    state: UserState = UserState.IDLE
    partner_id: Optional[int] = None
    last_message_ts: float = 0.0
    reports: int = 0
    is_banned: bool = False
    created_at: float = field(default_factory=time.time)

class MatchEngine:
    def __init__(self):
        self.profiles: Dict[int, UserProfile] = {}
        self.search_queue: List[int] = []
        self.active_pairs: Dict[int, int] = {}
        self.blocked: Dict[int, Set[int]] = defaultdict(set)
        self.lock = asyncio.Lock()

    async def get_or_create(self, user_id: int, username: str = None, first_name: str = "") -> UserProfile:
        if user_id not in self.profiles:
            self.profiles[user_id] = UserProfile(user_id=user_id, username=username, first_name=first_name or "User")
        else:
            p = self.profiles[user_id]
            if username:
                p.username = username
            if first_name:
                p.first_name = first_name
        return self.profiles[user_id]

    def is_compatible(self, a: UserProfile, b: UserProfile) -> bool:
        if a.user_id == b.user_id:
            return False
        if a.user_id in self.blocked[b.user_id] or b.user_id in self.blocked[a.user_id]:
            return False
        if a.is_banned or b.is_banned:
            return False
        if a.interest and a.interest != "any" and b.gender and b.gender != a.interest:
            return False
        if b.interest and b.interest != "any" and a.gender and a.gender != b.interest:
            return False
        return True

    async def try_match(self, user_id: int) -> Optional[int]:
        async with self.lock:
            if user_id not in self.search_queue:
                return None
            me = self.profiles[user_id]
            for candidate_id in list(self.search_queue):
                if candidate_id == user_id:
                    continue
                cand = self.profiles.get(candidate_id)
                if not cand or cand.state != UserState.SEARCHING:
                    continue
                if self.is_compatible(me, cand):
                    self.search_queue.remove(user_id)
                    self.search_queue.remove(candidate_id)
                    me.state = UserState.CHATTING
                    cand.state = UserState.CHATTING
                    me.partner_id = candidate_id
                    cand.partner_id = user_id
                    self.active_pairs[user_id] = candidate_id
                    self.active_pairs[candidate_id] = user_id
                    return candidate_id
            return None

    async def end_chat(self, user_id: int) -> Optional[int]:
        async with self.lock:
            partner = self.active_pairs.pop(user_id, None)
            if partner:
                self.active_pairs.pop(partner, None)
                if user_id in self.profiles:
                    self.profiles[user_id].state = UserState.IDLE
                    self.profiles[user_id].partner_id = None
                if partner in self.profiles:
                    self.profiles[partner].state = UserState.IDLE
                    self.profiles[partner].partner_id = None
            return partner

    async def stop_search(self, user_id: int):
        async with self.lock:
            if user_id in self.search_queue:
                self.search_queue.remove(user_id)
            if user_id in self.profiles:
                self.profiles[user_id].state = UserState.IDLE

engine = MatchEngine()

def main_menu_kb():
    return ReplyKeyboardMarkup([
        [KeyboardButton("💘 Find Love"), KeyboardButton("⚙️ Profile")],
        [KeyboardButton("🛑 Stop"), KeyboardButton("📜 Rules")]
    ], resize_keyboard=True)

def gender_kb():
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("👨 Male", callback_data="gender_m"),
        InlineKeyboardButton("👩 Female", callback_data="gender_f"),
        InlineKeyboardButton("🌈 Other", callback_data="gender_nb")
    ]])

def interest_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Looking for Guys", callback_data="int_m"),
         InlineKeyboardButton("Looking for Girls", callback_data="int_f")],
        [InlineKeyboardButton("Anyone", callback_data="int_any")]
    ])

def chat_controls_kb():
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("⏭ Next", callback_data="next"),
        InlineKeyboardButton("🛑 End", callback_data="end")
    ], [InlineKeyboardButton("🚨 Report", callback_data="report")]])

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    profile = await engine.get_or_create(user.id, user.username, user.first_name)

    if profile.is_banned:
        await update.message.reply_text("🚫 You are banned.")
        return

    text = f"💖 <b>Welcome to Love Finder</b>\n\nHey {user.first_name or 'boss'}!\nAnonymous matching. Real talks.\n\nSet your profile then hit 💘 Find Love."
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=main_menu_kb())

    if not profile.gender:
        profile.state = UserState.SETTING_GENDER
        await update.message.reply_text("What’s your gender?", reply_markup=gender_kb())

async def profile_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    profile = await engine.get_or_create(user.id, user.username, user.first_name)

    text = (f"⚙️ <b>Your Profile</b>\n\n"
            f"Name: {profile.first_name}\n"
            f"Gender: {profile.gender or 'not set'}\n"
            f"Age: {profile.age or 'not set'}\n"
            f"Looking for: {profile.interest or 'not set'}")
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)

    if not profile.gender:
        profile.state = UserState.SETTING_GENDER
        await update.message.reply_text("Set gender:", reply_markup=gender_kb())
    elif not profile.age:
        profile.state = UserState.SETTING_AGE
        await update.message.reply_text("Send your age (number only):")
    elif not profile.interest:
        profile.state = UserState.SETTING_INTEREST
        await update.message.reply_text("Who are you looking for?", reply_markup=interest_kb())

async def find_love(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    profile = await engine.get_or_create(user.id)

    if profile.is_banned:
        await update.message.reply_text("🚫 Banned.")
        return
    if profile.state == UserState.CHATTING:
        await update.message.reply_text("You’re already in a chat. End it first.")
        return
    if not (profile.gender and profile.age and profile.interest):
        await update.message.reply_text("Finish your profile first (⚙️ Profile).")
        return

    async with engine.lock:
        if user.id not in engine.search_queue:
            engine.search_queue.append(user.id)
        profile.state = UserState.SEARCHING

    await update.message.reply_text("🔍 Searching for someone...", reply_markup=ReplyKeyboardRemove())

    partner_id = await engine.try_match(user.id)
    if partner_id:
        await notify_match(context, user.id, partner_id)

async def notify_match(context: ContextTypes.DEFAULT_TYPE, uid1: int, uid2: int):
    text = "💘 <b>Match found!</b>\n\nYou are now connected anonymously.\nSay hi."
    kb = chat_controls_kb()
    for uid in (uid1, uid2):
        try:
            await context.bot.send_message(uid, text, parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception:
            pass

async def relay_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    profile = engine.profiles.get(user.id)
    if not profile or profile.state != UserState.CHATTING or not profile.partner_id:
        return

    now = time.time()
    if now - profile.last_message_ts < 1.0:
        return
    profile.last_message_ts = now

    partner_id = profile.partner_id
    text = update.message.text

    if text:
        try:
            await context.bot.send_message(partner_id, f"💬 {text}", reply_markup=chat_controls_kb())
        except Exception:
            await engine.end_chat(user.id)
            await update.message.reply_text("Partner left. Search again?", reply_markup=main_menu_kb())

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user = query.from_user
    profile = await engine.get_or_create(user.id)

    if data.startswith("gender_"):
        profile.gender = data.split("_")[1]
        profile.state = UserState.SETTING_AGE
        await query.edit_message_text("Send your age (just the number):")
        return

    if data.startswith("int_"):
        profile.interest = data.split("_")[1]
        profile.state = UserState.IDLE
        await query.edit_message_text("✅ Profile complete. Hit 💘 Find Love when ready.")
        return

    if data == "end":
        partner = await engine.end_chat(user.id)
        await query.edit_message_text("Chat ended.")
        if partner:
            try:
                await context.bot.send_message(partner, "💔 The other person left the chat.", reply_markup=main_menu_kb())
            except Exception:
                pass
        await context.bot.send_message(user.id, "Back to menu.", reply_markup=main_menu_kb())
        return

    if data == "next":
        partner = await engine.end_chat(user.id)
        if partner:
            try:
                await context.bot.send_message(partner, "⏭ Partner skipped you.", reply_markup=main_menu_kb())
            except Exception:
                pass
        profile.state = UserState.SEARCHING
        async with engine.lock:
            if user.id not in engine.search_queue:
                engine.search_queue.append(user.id)
        await query.edit_message_text("Looking for next match...")
        partner_id = await engine.try_match(user.id)
        if partner_id:
            await notify_match(context, user.id, partner_id)
        return

    if data == "report":
        if profile.partner_id:
            reported = engine.profiles.get(profile.partner_id)
            if reported:
                reported.reports += 1
                if reported.reports >= 5:
                    reported.is_banned = True
            await query.edit_message_text("Report received. Chat ended.")
            await engine.end_chat(user.id)
            await context.bot.send_message(user.id, "Thanks.", reply_markup=main_menu_kb())
        return

async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = (update.message.text or "").strip().lower()
    profile = await engine.get_or_create(user.id, user.username, user.first_name)

    if profile.state == UserState.SETTING_AGE:
        try:
            age = int(text)
            if 13 <= age <= 99:
                profile.age = age
                profile.state = UserState.SETTING_INTEREST
                await update.message.reply_text("Who are you looking for?", reply_markup=interest_kb())
            else:
                await update.message.reply_text("Age must be between 13-99.")
        except ValueError:
            await update.message.reply_text("Just send a number.")
        return

    if text in ("💘 find love", "find love"):
        await find_love(update, context)
        return
    if text in ("⚙️ profile", "profile"):
        await profile_cmd(update, context)
        return
    if text in ("🛑 stop", "stop"):
        if profile.state == UserState.SEARCHING:
            await engine.stop_search(user.id)
            await update.message.reply_text("Search cancelled.", reply_markup=main_menu_kb())
        elif profile.state == UserState.CHATTING:
            partner = await engine.end_chat(user.id)
            await update.message.reply_text("Chat ended.", reply_markup=main_menu_kb())
            if partner:
                try:
                    await context.bot.send_message(partner, "💔 Partner left.", reply_markup=main_menu_kb())
                except Exception:
                    pass
        else:
            await update.message.reply_text("Nothing to stop.", reply_markup=main_menu_kb())
        return
    if text in ("📜 rules", "rules"):
        await update.message.reply_text("📜 Rules\n1. Be respectful\n2. No spam or scams\n3. No under 18 content\n4. Report creeps")
        return

    if profile.state == UserState.CHATTING:
        await relay_message(update, context)
    else:
        await update.message.reply_text("Use the buttons or /start", reply_markup=main_menu_kb())

def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("profile", profile_cmd))
    app.add_handler(CommandHandler("find", find_love))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_router))

    logger.info("Love Finder starting...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
