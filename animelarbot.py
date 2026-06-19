import asyncio
import os
import pgdb as aiosqlite  # aiosqlite-uslubidagi API, lekin orqada PostgreSQL (Supabase)
import logging
import json
from datetime import datetime

from dotenv import load_dotenv

from aiogram import Bot, Dispatcher, F
from aiogram.types import (
    Message, CallbackQuery,
    ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove,
    InlineKeyboardMarkup, InlineKeyboardButton
)
from aiogram.filters import Command
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage

# ================= LOGGING =================
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")

# ================= CONFIG =================
load_dotenv()

TOKEN = os.getenv("BOT_TOKEN")
OWNER_ID = int(os.getenv("OWNER_ID", "8564193971"))
DATABASE_URL = os.getenv("DATABASE_URL")
DB_PATH = None  # endi ishlatilmaydi, faqat eski chaqiruvlar bilan moslik uchun qoldirilgan
PAGE_SIZE = 5

if not TOKEN:
    raise RuntimeError("BOT_TOKEN .env faylida topilmadi!")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL .env faylida topilmadi!")

bot = Bot(token=TOKEN)
dp = Dispatcher(storage=MemoryStorage())

# ================= PERMISSION CONSTANTS =================
ALL_PERMISSIONS = [
    "add_anime", "delete_anime", "edit_anime",
    "view_list", "search_anime", "broadcast",
    "view_users", "manage_admins"
]

PERMISSION_LABELS = {
    "add_anime":     "📤 Anime qo'shish",
    "delete_anime":  "🗑 Anime o'chirish",
    "edit_anime":    "✏️ Anime tahrirlash",
    "view_list":     "📋 Anime ro'yxati",
    "search_anime":  "🔍 Qidirish",
    "broadcast":     "📢 Broadcast",
    "view_users":    "👥 Foydalanuvchilar",
    "manage_admins": "👑 Admin boshqarish",
}

# ================= DB INIT =================
async def init_db():
    # PostgreSQL (Supabase) ulanish pool'ini yaratish
    await aiosqlite.init_pool(DATABASE_URL, min_size=1, max_size=10)
    pool = aiosqlite.get_pool()
    async with pool.acquire() as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS anime(
                id SERIAL PRIMARY KEY,
                code TEXT NOT NULL,
                episode_num INTEGER NOT NULL DEFAULT 1,
                name TEXT,
                description TEXT,
                file_id TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users(
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                last_seen TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS admins(
                user_id BIGINT PRIMARY KEY,
                added_by BIGINT,
                permissions TEXT,
                added_at TEXT
            )
        """)
        # Danger zone PIN saqlash uchun jadval
        await db.execute("""
            CREATE TABLE IF NOT EXISTS settings(
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        # Quyidagilar eski sqlite bazasida mavjud bo'lgan, lekin botda
        # hozircha ishlatilmayotgan jadvallar — kelajakda foydalanish uchun saqlanadi
        await db.execute("""
            CREATE TABLE IF NOT EXISTS likes(
                user_id BIGINT,
                anime_code TEXT,
                PRIMARY KEY (user_id, anime_code)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS required_channels(
                id SERIAL PRIMARY KEY,
                channel_id TEXT NOT NULL,
                channel_name TEXT,
                invite_link TEXT
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS danger_settings(
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
    logging.info("Database initialized (PostgreSQL/Supabase)")

# ================= HELPERS =================
async def is_admin(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id FROM admins WHERE user_id=?", (user_id,)) as cur:
            return await cur.fetchone() is not None

async def get_permissions(user_id: int) -> list:
    if user_id == OWNER_ID:
        return ALL_PERMISSIONS
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT permissions FROM admins WHERE user_id=?", (user_id,)) as cur:
            row = await cur.fetchone()
    if not row:
        return []
    return json.loads(row[0]) if row[0] else []

async def has_perm(user_id: int, perm: str) -> bool:
    return perm in await get_permissions(user_id)

# ================= PIN HELPERS =================
async def get_danger_pin() -> str | None:
    """Bazadan PIN ni olish. None = hali o'rnatilmagan."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT value FROM settings WHERE key='danger_pin'") as cur:
            row = await cur.fetchone()
    return row[0] if row else None

async def set_danger_pin(pin: str):
    """PIN ni bazaga saqlash."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO settings(key, value) VALUES('danger_pin', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",
            (pin,)
        )
        await db.commit()

async def build_admin_menu(user_id: int) -> ReplyKeyboardMarkup:
    perms = await get_permissions(user_id)
    rows = []
    row = []
    btn_map = [
        ("add_anime",     "📤 Anime qo'shish"),
        ("view_list",     "📋 Anime ro'yxati"),
        ("edit_anime",    "✏️ Anime tahrirlash"),
        ("delete_anime",  "🗑 Anime o'chirish"),
        ("search_anime",  "🔍 Qidirish"),
        ("broadcast",     "📢 Broadcast"),
        ("view_users",    "👥 Foydalanuvchilar"),
        ("manage_admins", "👑 Admin boshqarish"),
    ]
    allowed = [(perm, label) for perm, label in btn_map if perm in perms]
    for i, (_, label) in enumerate(allowed):
        row.append(KeyboardButton(text=label))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([KeyboardButton(text="📊 Statistika")])
    if user_id == OWNER_ID:
        rows.append([KeyboardButton(text="⚠️ Taqiqlangan buyruqlar")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)

# ================= FSM =================
class AnimeState(StatesGroup):
    waiting_video    = State()
    waiting_code     = State()
    waiting_episode  = State()
    waiting_name     = State()
    waiting_desc     = State()
    waiting_more     = State()
    delete_code      = State()
    edit_choose_code = State()
    edit_field_pick  = State()
    edit_new_value   = State()
    search_query     = State()
    broadcast_text   = State()
    broadcast_photo  = State()
    add_admin_id     = State()
    add_admin_perms  = State()

# Danger zone uchun alohida FSM
class DangerState(StatesGroup):
    set_pin    = State()   # Birinchi marta PIN o'rnatish
    enter_pin  = State()   # Har safar PIN kiritish
    change_pin_old = State()  # Eski PIN kiritish (o'zgartirish uchun)
    change_pin_new = State()  # Yangi PIN kiritish

# ================= KEYBOARDS =================
def cancel_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Bekor qilish", callback_data="cancel")]
    ])

def yes_no_kb(yes_cb: str, no_cb: str):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Ha", callback_data=yes_cb),
        InlineKeyboardButton(text="❌ Yo'q", callback_data=no_cb),
    ]])

def delete_confirm_kb(code: str):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Ha, o'chir", callback_data=f"del_yes:{code}"),
        InlineKeyboardButton(text="❌ Yo'q", callback_data="del_no"),
    ]])

def delete_ep_confirm_kb(ep_id: int, code: str):
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Ha, o'chir", callback_data=f"delep_yes:{ep_id}:{code}"),
        InlineKeyboardButton(text="❌ Yo'q", callback_data=f"ep_list:{code}:0"),
    ]])

def edit_field_kb(code: str):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Nomni o'zgartirish",    callback_data=f"edit_name:{code}")],
        [InlineKeyboardButton(text="📝 Tavsifni o'zgartirish", callback_data=f"edit_desc:{code}")],
        [InlineKeyboardButton(text="🔢 Kodni o'zgartirish",    callback_data=f"edit_code:{code}")],
        [InlineKeyboardButton(text="❌ Bekor qilish",           callback_data="cancel")],
    ])

def anime_list_kb(animes, page, total):
    buttons = []
    for code, name, ep_count in animes:
        label = f"🎬 {name or code} | #{code} ({ep_count} qism)"
        buttons.append([InlineKeyboardButton(text=label, callback_data=f"anime_info:{code}")])
    nav = []
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"page:{page-1}"))
    nav.append(InlineKeyboardButton(text=f"{page+1}/{total_pages}", callback_data="noop"))
    if (page + 1) * PAGE_SIZE < total:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"page:{page+1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton(text="🔄 Yangilash", callback_data=f"page:{page}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def anime_action_kb(code: str):
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✏️ Tahrirlash", callback_data=f"edit_start:{code}"),
            InlineKeyboardButton(text="🗑 O'chirish",  callback_data=f"del_ask:{code}"),
        ],
        [InlineKeyboardButton(text="📺 Episodlar",     callback_data=f"ep_list:{code}:0")],
        [InlineKeyboardButton(text="➕ Episode qo'sh", callback_data=f"add_ep:{code}")],
        [InlineKeyboardButton(text="⬅️ Ro'yxat",       callback_data="page:0")],
    ])

def episode_list_kb(episodes, code, page, total):
    buttons = []
    for ep_id, ep_num, ep_name in episodes:
        label = f"📺 {ep_num}-qism: {ep_name or 'Nomsiz'}"
        buttons.append([InlineKeyboardButton(text=label, callback_data=f"ep_info:{ep_id}:{code}")])
    nav = []
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"ep_list:{code}:{page-1}"))
    nav.append(InlineKeyboardButton(text=f"{page+1}/{total_pages}", callback_data="noop"))
    if (page + 1) * PAGE_SIZE < total:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"ep_list:{code}:{page+1}"))
    if nav:
        buttons.append(nav)
    buttons.append([InlineKeyboardButton(text="⬅️ Animega qaytish", callback_data=f"anime_info:{code}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def users_list_kb(users_data, page, total):
    buttons = []
    for uid, username, fname, last_seen in users_data:
        name = fname or username or str(uid)
        seen = (last_seen or "")[:10]
        buttons.append([InlineKeyboardButton(text=f"👤 {name} | {seen}", callback_data="noop")])
    nav = []
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"users_page:{page-1}"))
    nav.append(InlineKeyboardButton(text=f"{page+1}/{total_pages}", callback_data="noop"))
    if (page + 1) * PAGE_SIZE < total:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"users_page:{page+1}"))
    if nav:
        buttons.append(nav)
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def add_admin_confirm_kb(target_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Ha, admin qil", callback_data=f"admin_yes:{target_id}"),
            InlineKeyboardButton(text="❌ Yo'q",           callback_data="cancel"),
        ]
    ])

def permission_select_kb(target_id: int, selected: list):
    buttons = []
    for perm in ALL_PERMISSIONS:
        tick = "✅" if perm in selected else "⬜"
        buttons.append([InlineKeyboardButton(
            text=f"{tick} {PERMISSION_LABELS[perm]}",
            callback_data=f"perm_toggle:{target_id}:{perm}"
        )])
    buttons.append([
        InlineKeyboardButton(text="☑️ Hammasini tanlash", callback_data=f"perm_all:{target_id}"),
        InlineKeyboardButton(text="🗑 Tozalash",           callback_data=f"perm_none:{target_id}"),
    ])
    buttons.append([InlineKeyboardButton(text="💾 Saqlash", callback_data=f"perm_save:{target_id}")])
    buttons.append([InlineKeyboardButton(text="❌ Bekor",   callback_data="cancel")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def admin_list_kb(admins_data):
    buttons = []
    for uid, fname, perms_json, added_at in admins_data:
        pcount = len(json.loads(perms_json)) if perms_json else 0
        buttons.append([InlineKeyboardButton(
            text=f"👤 {fname or uid} | {pcount} ruxsat",
            callback_data=f"admin_detail:{uid}"
        )])
    buttons.append([InlineKeyboardButton(text="➕ Yangi admin", callback_data="new_admin")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def admin_detail_kb(target_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ Ruxsatlarni tahrirlash", callback_data=f"admin_edit_perms:{target_id}")],
        [InlineKeyboardButton(text="🗑 Adminlikdan olish",        callback_data=f"admin_remove:{target_id}")],
        [InlineKeyboardButton(text="⬅️ Orqaga",                   callback_data="admins_list")],
    ])

# ================= START =================
@dp.message(Command("start"))
async def start(message: Message):
    uid = message.from_user.id
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO users(user_id, username, first_name, last_seen) VALUES(?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, "
            "first_name=excluded.first_name, last_seen=excluded.last_seen",
            (uid, message.from_user.username, message.from_user.first_name, now)
        )
        await db.commit()

    if await is_admin(uid):
        kb = await build_admin_menu(uid)
        await message.answer("👑 Admin panel", reply_markup=kb)
    else:
        await message.answer("🎬 Anime kodini yuboring:", reply_markup=ReplyKeyboardRemove())

@dp.message(Command("admin"))
async def cmd_admin(message: Message):
    if not await is_admin(message.from_user.id):
        await message.answer("⛔ Admin emassiz")
        return
    kb = await build_admin_menu(message.from_user.id)
    await message.answer("👑 Admin panel", reply_markup=kb)

# ================= CANCEL =================
@dp.callback_query(F.data == "cancel")
async def cancel_cb(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text("❌ Bekor qilindi")
    await call.answer()

@dp.callback_query(F.data == "noop")
async def noop_cb(call: CallbackQuery):
    await call.answer()

# ================= STATISTIKA =================
@dp.message(F.text == "📊 Statistika")
async def stats(message: Message):
    if not await is_admin(message.from_user.id):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM users") as cur:
            users_count = (await cur.fetchone())[0]
        async with db.execute("SELECT COUNT(DISTINCT code) FROM anime") as cur:
            anime_count = (await cur.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM anime") as cur:
            ep_count = (await cur.fetchone())[0]
        async with db.execute("SELECT COUNT(*) FROM admins") as cur:
            admin_count = (await cur.fetchone())[0]

    await message.answer(
        f"📊 <b>STATISTIKA</b>\n\n"
        f"👥 Foydalanuvchilar: <b>{users_count}</b>\n"
        f"🎬 Anime (unikal kod): <b>{anime_count}</b>\n"
        f"📺 Jami episodlar: <b>{ep_count}</b>\n"
        f"👑 Adminlar: <b>{admin_count}</b>",
        parse_mode="HTML"
    )

# ================= TAQIQLANGAN BUYRUQLAR (PIN HIMOYASI) =================

def danger_zone_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 Barcha animeni o'chirish",         callback_data="danger_del_all_anime")],
        [InlineKeyboardButton(text="👥 Barcha foydalanuvchini o'chirish", callback_data="danger_del_all_users")],
        [InlineKeyboardButton(text="👑 Barcha adminlarni o'chirish",      callback_data="danger_del_all_admins")],
        [InlineKeyboardButton(text="🔄 Bazani to'liq tozalash",           callback_data="danger_reset_db")],
        [InlineKeyboardButton(text="🚫 Botni o'chirish (shutdown)",       callback_data="danger_shutdown")],
        [InlineKeyboardButton(text="🔑 Kodni o'zgartirish",               callback_data="danger_change_pin")],
        [InlineKeyboardButton(text="❌ Yopish",                            callback_data="cancel")],
    ])

def danger_confirm_kb(action: str):
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ HA, ishonch bilan!", callback_data=f"danger_confirm:{action}"),
            InlineKeyboardButton(text="❌ Yo'q, bekor",        callback_data="danger_back"),
        ]
    ])

def cancel_danger_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ Bekor qilish", callback_data="danger_cancel_pin")]
    ])

@dp.message(F.text == "⚠️ Taqiqlangan buyruqlar")
async def danger_zone_entry(message: Message, state: FSMContext):
    """
    Birinchi marta kirganda → PIN o'rnatish so'raladi.
    Keyingi safar → PIN kiritish so'raladi.
    """
    if message.from_user.id != OWNER_ID:
        await message.answer("⛔ Bu bo'lim faqat bosh admin uchun!")
        return

    existing_pin = await get_danger_pin()

    if existing_pin is None:
        # Hali PIN o'rnatilmagan — yangi PIN o'rnat
        await state.set_state(DangerState.set_pin)
        await message.answer(
            "🔐 <b>Taqiqlangan buyruqlar</b>\n\n"
            "⚠️ Bu bo'lim birinchi marta ochilmoqda.\n"
            "🔑 Iltimos, himoya kodi (PIN) o'rnating:\n\n"
            "<i>Kamida 4 ta raqam yuboring</i>",
            parse_mode="HTML",
            reply_markup=ReplyKeyboardRemove()
        )
    else:
        # PIN mavjud — kirish uchun PIN so'ra
        await state.set_state(DangerState.enter_pin)
        await message.answer(
            "🔐 <b>Taqiqlangan buyruqlar</b>\n\n"
            "🔑 Himoya kodini kiriting:",
            parse_mode="HTML",
            reply_markup=ReplyKeyboardRemove()
        )


@dp.message(DangerState.set_pin)
async def danger_set_pin(message: Message, state: FSMContext):
    """Birinchi marta PIN o'rnatish."""
    if message.from_user.id != OWNER_ID:
        return
    pin = message.text.strip() if message.text else ""
    if len(pin) < 4 or not pin.isdigit():
        await message.answer(
            "❌ PIN kamida 4 ta <b>raqam</b> bo'lishi kerak!\nQayta kiriting:",
            parse_mode="HTML"
        )
        return
    await set_danger_pin(pin)
    await state.clear()
    # Admin menusini qaytarish
    kb = await build_admin_menu(OWNER_ID)
    await message.answer(
        f"✅ <b>PIN muvaffaqiyatli o'rnatildi!</b>\n"
        f"🔑 Sizning PIN: <tg-spoiler>{pin}</tg-spoiler>\n\n"
        f"⚠️ Endi har safar taqiqlangan buyruqlarga kirishda PIN so'raladi.",
        parse_mode="HTML",
        reply_markup=kb
    )
    # Hoziroq danger zone ochish
    await message.answer(
        "⚠️ <b>TAQIQLANGAN BUYRUQLAR</b>\n\n"
        "🔴 Bu bo'limdagi amallar <b>qaytarib bo'lmaydigan</b> o'zgarishlar qiladi!\n"
        "Har bir tugma bosilganda tasdiqlash so'raladi.",
        reply_markup=danger_zone_kb(),
        parse_mode="HTML"
    )


@dp.message(DangerState.enter_pin)
async def danger_enter_pin(message: Message, state: FSMContext):
    """Har safar kirish uchun PIN tekshirish."""
    if message.from_user.id != OWNER_ID:
        return
    entered = message.text.strip() if message.text else ""
    correct_pin = await get_danger_pin()

    if entered != correct_pin:
        await message.answer(
            "❌ <b>Noto'g'ri kod!</b>\n\nQayta urinib ko'ring:",
            parse_mode="HTML"
        )
        return

    await state.clear()
    kb = await build_admin_menu(OWNER_ID)
    await message.answer("✅ Kod to'g'ri!", reply_markup=kb)
    await message.answer(
        "⚠️ <b>TAQIQLANGAN BUYRUQLAR</b>\n\n"
        "🔴 Bu bo'limdagi amallar <b>qaytarib bo'lmaydigan</b> o'zgarishlar qiladi!\n"
        "Har bir tugma bosilganda tasdiqlash so'raladi.",
        reply_markup=danger_zone_kb(),
        parse_mode="HTML"
    )


# ================= PIN O'ZGARTIRISH =================

@dp.callback_query(F.data == "danger_change_pin")
async def danger_change_pin_start(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != OWNER_ID:
        await call.answer("⛔"); return
    await state.set_state(DangerState.change_pin_old)
    await call.message.edit_text(
        "🔑 <b>Kodni o'zgartirish</b>\n\n"
        "Avval <b>eski</b> kodni kiriting:",
        reply_markup=cancel_danger_kb(),
        parse_mode="HTML"
    )
    await call.answer()


@dp.message(DangerState.change_pin_old)
async def danger_change_pin_old(message: Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        return
    entered = message.text.strip() if message.text else ""
    correct_pin = await get_danger_pin()
    if entered != correct_pin:
        await message.answer(
            "❌ <b>Eski kod noto'g'ri!</b>\nQayta kiriting:",
            parse_mode="HTML"
        )
        return
    await state.set_state(DangerState.change_pin_new)
    await message.answer(
        "✅ To'g'ri!\n\n🔑 Endi <b>yangi</b> kodni kiriting:\n<i>(Kamida 4 ta raqam)</i>",
        parse_mode="HTML"
    )


@dp.message(DangerState.change_pin_new)
async def danger_change_pin_new(message: Message, state: FSMContext):
    if message.from_user.id != OWNER_ID:
        return
    new_pin = message.text.strip() if message.text else ""
    if len(new_pin) < 4 or not new_pin.isdigit():
        await message.answer(
            "❌ PIN kamida 4 ta <b>raqam</b> bo'lishi kerak!\nQayta kiriting:",
            parse_mode="HTML"
        )
        return
    await set_danger_pin(new_pin)
    await state.clear()
    kb = await build_admin_menu(OWNER_ID)
    await message.answer(
        f"✅ <b>PIN muvaffaqiyatli o'zgartirildi!</b>\n"
        f"🔑 Yangi PIN: <tg-spoiler>{new_pin}</tg-spoiler>",
        parse_mode="HTML",
        reply_markup=kb
    )
    # Danger zone qayta ko'rsatish
    await message.answer(
        "⚠️ <b>TAQIQLANGAN BUYRUQLAR</b>\n\n"
        "🔴 Bu bo'limdagi amallar <b>qaytarib bo'lmaydigan</b> o'zgarishlar qiladi!",
        reply_markup=danger_zone_kb(),
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "danger_cancel_pin")
async def danger_cancel_pin_cb(call: CallbackQuery, state: FSMContext):
    if call.from_user.id != OWNER_ID:
        await call.answer("⛔"); return
    await state.clear()
    await call.message.edit_text(
        "⚠️ <b>TAQIQLANGAN BUYRUQLAR</b>\n\n"
        "🔴 Bu bo'limdagi amallar <b>qaytarib bo'lmaydigan</b> o'zgarishlar qiladi!",
        reply_markup=danger_zone_kb(),
        parse_mode="HTML"
    )
    await call.answer()


# ================= DANGER ZONE AMALLAR =================

@dp.callback_query(F.data == "danger_back")
async def danger_back_cb(call: CallbackQuery):
    if call.from_user.id != OWNER_ID:
        await call.answer("⛔"); return
    await call.message.edit_text(
        "⚠️ <b>TAQIQLANGAN BUYRUQLAR</b>\n\n"
        "🔴 Bu bo'limdagi amallar <b>qaytarib bo'lmaydigan</b> o'zgarishlar qiladi!\n"
        "Har bir tugma bosilganda tasdiqlash so'raladi.",
        reply_markup=danger_zone_kb(),
        parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data == "danger_del_all_anime")
async def danger_del_all_anime_ask(call: CallbackQuery):
    if call.from_user.id != OWNER_ID:
        await call.answer("⛔"); return
    await call.message.edit_text(
        "🗑 <b>Barcha animeni o'chirish</b>\n\n"
        "⚠️ Bazadagi <b>BARCHA</b> anime va episodlar o'chib ketadi!\n"
        "Bu amalni qaytarib bo'lmaydi. Ishonchingiz komilmi?",
        reply_markup=danger_confirm_kb("del_all_anime"),
        parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data == "danger_del_all_users")
async def danger_del_all_users_ask(call: CallbackQuery):
    if call.from_user.id != OWNER_ID:
        await call.answer("⛔"); return
    await call.message.edit_text(
        "👥 <b>Barcha foydalanuvchini o'chirish</b>\n\n"
        "⚠️ Ro'yxatdagi <b>BARCHA</b> foydalanuvchilar o'chib ketadi!\n"
        "Bu amalni qaytarib bo'lmaydi. Ishonchingiz komilmi?",
        reply_markup=danger_confirm_kb("del_all_users"),
        parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data == "danger_del_all_admins")
async def danger_del_all_admins_ask(call: CallbackQuery):
    if call.from_user.id != OWNER_ID:
        await call.answer("⛔"); return
    await call.message.edit_text(
        "👑 <b>Barcha adminlarni o'chirish</b>\n\n"
        "⚠️ Siz (bosh admin) qolasiz, lekin boshqa <b>BARCHA</b> adminlar o'chiriladi!\n"
        "Bu amalni qaytarib bo'lmaydi. Ishonchingiz komilmi?",
        reply_markup=danger_confirm_kb("del_all_admins"),
        parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data == "danger_reset_db")
async def danger_reset_db_ask(call: CallbackQuery):
    if call.from_user.id != OWNER_ID:
        await call.answer("⛔"); return
    await call.message.edit_text(
        "🔄 <b>Bazani to'liq tozalash</b>\n\n"
        "⚠️ Animalar, foydalanuvchilar va adminlar — <b>HAMMASI</b> o'chib ketadi!\n"
        "Bot yangidek bo'lib qayta ishga tushadi. Ishonchingiz komilmi?",
        reply_markup=danger_confirm_kb("reset_db"),
        parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data == "danger_shutdown")
async def danger_shutdown_ask(call: CallbackQuery):
    if call.from_user.id != OWNER_ID:
        await call.answer("⛔"); return
    await call.message.edit_text(
        "🚫 <b>Botni o'chirish</b>\n\n"
        "⚠️ Bot to'xtatiladi va serverda qayta ishga tushirmasangiz ishlamaydi!\n"
        "Ishonchingiz komilmi?",
        reply_markup=danger_confirm_kb("shutdown"),
        parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data.startswith("danger_confirm:"))
async def danger_confirm_cb(call: CallbackQuery):
    if call.from_user.id != OWNER_ID:
        await call.answer("⛔"); return
    action = call.data.split(":", 1)[1]

    if action == "del_all_anime":
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM anime")
            await db.commit()
        await call.message.edit_text(
            "✅ <b>Barcha anime o'chirildi!</b>\nBaza bo'shatildi.",
            parse_mode="HTML"
        )

    elif action == "del_all_users":
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM users")
            await db.commit()
        await call.message.edit_text(
            "✅ <b>Barcha foydalanuvchilar o'chirildi!</b>",
            parse_mode="HTML"
        )

    elif action == "del_all_admins":
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM admins WHERE user_id != ?", (OWNER_ID,))
            await db.commit()
        await call.message.edit_text(
            "✅ <b>Barcha adminlar o'chirildi!</b>\nFaqat siz (bosh admin) qoldingiz.",
            parse_mode="HTML"
        )

    elif action == "reset_db":
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM anime")
            await db.execute("DELETE FROM users")
            await db.execute("DELETE FROM admins WHERE user_id != ?", (OWNER_ID,))
            await db.commit()
        await call.message.edit_text(
            "✅ <b>Baza to'liq tozalandi!</b>\nAnime, foydalanuvchilar va adminlar o'chirildi.",
            parse_mode="HTML"
        )

    elif action == "shutdown":
        await call.message.edit_text(
            "🚫 <b>Bot o'chirilmoqda...</b>\nXayr! 👋",
            parse_mode="HTML"
        )
        await call.answer()
        import os, signal
        os.kill(os.getpid(), signal.SIGTERM)
        return

    await call.answer("✅ Amal bajarildi")

# ================= ANIME RO'YXATI =================
@dp.message(F.text == "📋 Anime ro'yxati")
async def anime_list_msg(message: Message):
    if not await has_perm(message.from_user.id, "view_list"):
        return
    await show_list_page(message, 0, send_new=True)

async def show_list_page(message: Message, page: int, send_new=False):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(DISTINCT code) FROM anime") as cur:
            total = (await cur.fetchone())[0]
        offset = page * PAGE_SIZE
        async with db.execute(
            "SELECT code, MAX(name) as name, COUNT(*) as ep_count "
            "FROM anime GROUP BY code ORDER BY MIN(id) LIMIT ? OFFSET ?",
            (PAGE_SIZE, offset)
        ) as cur:
            animes = await cur.fetchall()

    if total == 0:
        await message.answer("📭 Bazada hech qanday anime yo'q")
        return

    kb = anime_list_kb(animes, page, total)
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    text = f"📋 <b>Anime ro'yxati</b>\nSahifa: {page+1}/{total_pages} | Jami: {total} ta anime"
    if send_new:
        await message.answer(text, reply_markup=kb, parse_mode="HTML")
    else:
        await message.edit_text(text, reply_markup=kb, parse_mode="HTML")

@dp.callback_query(F.data.startswith("page:"))
async def page_cb(call: CallbackQuery):
    if not await has_perm(call.from_user.id, "view_list"):
        await call.answer("⛔ Ruxsat yo'q"); return
    page = int(call.data.split(":")[1])
    await show_list_page(call.message, page, send_new=False)
    await call.answer()

@dp.callback_query(F.data.startswith("anime_info:"))
async def anime_info_cb(call: CallbackQuery):
    if not await is_admin(call.from_user.id):
        await call.answer("⛔"); return
    code = call.data.split(":", 1)[1]
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT MAX(name), MAX(description), COUNT(*) FROM anime WHERE code=?", (code,)
        ) as cur:
            row = await cur.fetchone()
    if not row or row[2] == 0:
        await call.answer("❌ Topilmadi"); return
    name, desc, ep_count = row
    text = (
        f"🎬 <b>{name or code}</b>\n"
        f"🔢 Kod: <code>{code}</code>\n"
        f"📺 Qismlar: <b>{ep_count}</b>\n"
    )
    if desc:
        text += f"📝 {desc}"
    await call.message.edit_text(text, reply_markup=anime_action_kb(code), parse_mode="HTML")
    await call.answer()

# ================= EPISODE LIST =================
@dp.callback_query(F.data.startswith("ep_list:"))
async def ep_list_cb(call: CallbackQuery):
    if not await is_admin(call.from_user.id):
        await call.answer("⛔"); return
    parts = call.data.split(":")
    code = parts[1]
    page = int(parts[2])
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM anime WHERE code=?", (code,)) as cur:
            total = (await cur.fetchone())[0]
        offset = page * PAGE_SIZE
        async with db.execute(
            "SELECT id, episode_num, name FROM anime WHERE code=? ORDER BY episode_num LIMIT ? OFFSET ?",
            (code, PAGE_SIZE, offset)
        ) as cur:
            episodes = await cur.fetchall()
    kb = episode_list_kb(episodes, code, page, total)
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    await call.message.edit_text(
        f"📺 <b>{code}</b> episodlari\nSahifa: {page+1}/{total_pages} | Jami: {total}",
        reply_markup=kb, parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data.startswith("ep_info:"))
async def ep_info_cb(call: CallbackQuery):
    if not await is_admin(call.from_user.id):
        await call.answer("⛔"); return
    parts = call.data.split(":")
    ep_id = int(parts[1])
    code = parts[2]
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT episode_num, name, description, file_id FROM anime WHERE id=?", (ep_id,)
        ) as cur:
            row = await cur.fetchone()
    if not row:
        await call.answer("❌ Topilmadi"); return
    ep_num, name, desc, file_id = row
    text = (
        f"📺 <b>{ep_num}-qism</b>\n"
        f"🎬 Nomi: {name or '—'}\n"
        f"📝 Tavsif: {desc or '—'}\n"
        f"🆔 file_id: <code>{(file_id or '')[:30]}...</code>"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🗑 O'chirish", callback_data=f"delep_ask:{ep_id}:{code}")],
        [InlineKeyboardButton(text="⬅️ Orqaga",   callback_data=f"ep_list:{code}:0")],
    ])
    await call.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await call.answer()

# ================= ADD ANIME =================
@dp.message(F.text == "📤 Anime qo'shish")
async def add_anime_msg(message: Message, state: FSMContext):
    if not await has_perm(message.from_user.id, "add_anime"):
        return
    await state.set_state(AnimeState.waiting_video)
    await message.answer("🎬 Video yuboring:", reply_markup=cancel_kb())

@dp.message(AnimeState.waiting_video)
async def add_get_video(message: Message, state: FSMContext):
    if not await has_perm(message.from_user.id, "add_anime"):
        return
    file_id = None
    if message.video:
        file_id = message.video.file_id
    elif message.document:
        file_id = message.document.file_id
    if not file_id:
        await message.answer("❌ Video yoki file yuboring", reply_markup=cancel_kb())
        return
    await state.update_data(file_id=file_id)
    await state.set_state(AnimeState.waiting_code)
    await message.answer("🔢 Anime kodini yuboring:", reply_markup=cancel_kb())

@dp.message(AnimeState.waiting_code)
async def add_get_code(message: Message, state: FSMContext):
    if not await has_perm(message.from_user.id, "add_anime"):
        return
    code = message.text.strip()
    await state.update_data(code=code)
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COALESCE(MAX(episode_num),0)+1 FROM anime WHERE code=?", (code,)
        ) as cur:
            next_ep = (await cur.fetchone())[0]
    await state.update_data(episode_num=next_ep)
    await state.set_state(AnimeState.waiting_name)
    await message.answer(
        f"📝 Anime nomini yuboring:\n<i>(Bu {next_ep}-qism bo'ladi)</i>",
        reply_markup=cancel_kb(), parse_mode="HTML"
    )

@dp.message(AnimeState.waiting_name)
async def add_get_name(message: Message, state: FSMContext):
    if not await has_perm(message.from_user.id, "add_anime"):
        return
    await state.update_data(name=message.text.strip())
    await state.set_state(AnimeState.waiting_desc)
    await message.answer(
        "📝 Qisqacha tavsif yuboring:\n<i>(O'tkazib yuborish uchun — yuboring)</i>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⏭ O'tkazib yuborish", callback_data="skip_desc")],
            [InlineKeyboardButton(text="❌ Bekor qilish",       callback_data="cancel")],
        ]),
        parse_mode="HTML"
    )

@dp.callback_query(F.data == "skip_desc")
async def skip_desc_cb(call: CallbackQuery, state: FSMContext):
    await state.update_data(description=None)
    await _save_episode(call.message, state, edit=True)
    await call.answer()

@dp.message(AnimeState.waiting_desc)
async def add_get_desc(message: Message, state: FSMContext):
    if not await has_perm(message.from_user.id, "add_anime"):
        return
    await state.update_data(description=message.text.strip())
    await _save_episode(message, state)

async def _save_episode(message: Message, state: FSMContext, edit=False):
    data = await state.get_data()
    file_id = data.get("file_id")
    code = data.get("code")
    episode_num = data.get("episode_num", 1)
    name = data.get("name")
    description = data.get("description")

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT INTO anime(code, episode_num, name, description, file_id) VALUES(?,?,?,?,?)",
                (code, episode_num, name, description, file_id)
            )
            await db.commit()

        text = (
            f"✅ <b>Saqlandi!</b>\n\n"
            f"🎬 <b>{name}</b>\n"
            f"🔢 Kod: <code>{code}</code>\n"
            f"📺 Qism: <b>{episode_num}</b>\n"
        )
        if description:
            text += f"📝 {description}"

        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➕ Yana qism qo'shish", callback_data=f"add_ep:{code}")],
            [InlineKeyboardButton(text="✅ Tayyor",              callback_data="cancel")],
        ])
        if edit:
            await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        else:
            await message.answer(text, reply_markup=kb, parse_mode="HTML")
    except Exception as e:
        logging.error(f"DB ERROR: {e}")
        if edit:
            await message.edit_text(f"❌ Xatolik: {e}")
        else:
            await message.answer(f"❌ Xatolik: {e}")
    await state.clear()

@dp.callback_query(F.data.startswith("add_ep:"))
async def add_ep_cb(call: CallbackQuery, state: FSMContext):
    if not await has_perm(call.from_user.id, "add_anime"):
        await call.answer("⛔ Ruxsat yo'q"); return
    code = call.data.split(":", 1)[1]
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COALESCE(MAX(episode_num),0)+1 FROM anime WHERE code=?", (code,)
        ) as cur:
            next_ep = (await cur.fetchone())[0]
    await state.update_data(code=code, episode_num=next_ep)
    await state.set_state(AnimeState.waiting_video)
    await call.message.edit_text(
        f"📺 <b>{code}</b> uchun {next_ep}-qism videosini yuboring:",
        reply_markup=cancel_kb(), parse_mode="HTML"
    )
    await call.answer()

# ================= DELETE ANIME =================
@dp.message(F.text == "🗑 Anime o'chirish")
async def delete_start_msg(message: Message, state: FSMContext):
    if not await has_perm(message.from_user.id, "delete_anime"):
        return
    await state.set_state(AnimeState.delete_code)
    await message.answer("🗑 O'chirish uchun kodni yuboring:", reply_markup=cancel_kb())

@dp.message(AnimeState.delete_code)
async def delete_ask_msg(message: Message, state: FSMContext):
    code = message.text.strip()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT MAX(name), COUNT(*) FROM anime WHERE code=?", (code,)
        ) as cur:
            row = await cur.fetchone()
    if not row or row[1] == 0:
        await message.answer("❌ Topilmadi", reply_markup=cancel_kb())
        return
    await state.clear()
    await message.answer(
        f"🗑 <b>{row[0] or code}</b> va uning barcha {row[1]} qismini o'chirishni tasdiqlaysizmi?",
        reply_markup=delete_confirm_kb(code), parse_mode="HTML"
    )

@dp.callback_query(F.data.startswith("del_ask:"))
async def del_ask_cb(call: CallbackQuery):
    if not await has_perm(call.from_user.id, "delete_anime"):
        await call.answer("⛔ Ruxsat yo'q"); return
    code = call.data.split(":", 1)[1]
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT MAX(name), COUNT(*) FROM anime WHERE code=?", (code,)) as cur:
            row = await cur.fetchone()
    if not row or row[1] == 0:
        await call.answer("❌ Topilmadi"); return
    await call.message.edit_text(
        f"🗑 <b>{row[0] or code}</b> va uning barcha {row[1]} qismini o'chirishni tasdiqlaysizmi?",
        reply_markup=delete_confirm_kb(code), parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data.startswith("del_yes:"))
async def del_yes_cb(call: CallbackQuery):
    if not await has_perm(call.from_user.id, "delete_anime"):
        await call.answer("⛔"); return
    code = call.data.split(":", 1)[1]
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT MAX(name) FROM anime WHERE code=?", (code,)) as cur:
            row = await cur.fetchone()
        await db.execute("DELETE FROM anime WHERE code=?", (code,))
        await db.commit()
    name = row[0] if row else code
    await call.message.edit_text(f"🗑 <b>{name}</b> o'chirildi!", parse_mode="HTML")
    await call.answer()

@dp.callback_query(F.data == "del_no")
async def del_no_cb(call: CallbackQuery):
    await call.message.edit_text("❌ O'chirish bekor qilindi")
    await call.answer()

@dp.callback_query(F.data.startswith("delep_ask:"))
async def delep_ask_cb(call: CallbackQuery):
    if not await has_perm(call.from_user.id, "delete_anime"):
        await call.answer("⛔"); return
    parts = call.data.split(":")
    ep_id = int(parts[1])
    code = parts[2]
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT episode_num, name FROM anime WHERE id=?", (ep_id,)) as cur:
            row = await cur.fetchone()
    if not row:
        await call.answer("❌ Topilmadi"); return
    await call.message.edit_text(
        f"🗑 <b>{row[1] or ''} {row[0]}-qism</b>ni o'chirishni tasdiqlaysizmi?",
        reply_markup=delete_ep_confirm_kb(ep_id, code), parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data.startswith("delep_yes:"))
async def delep_yes_cb(call: CallbackQuery):
    if not await has_perm(call.from_user.id, "delete_anime"):
        await call.answer("⛔"); return
    parts = call.data.split(":")
    ep_id = int(parts[1])
    code = parts[2]
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM anime WHERE id=?", (ep_id,))
        await db.commit()
    await call.message.edit_text(
        "🗑 Epizod o'chirildi!",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Episodlar", callback_data=f"ep_list:{code}:0")]
        ])
    )
    await call.answer()

# ================= EDIT ANIME =================
@dp.message(F.text == "✏️ Anime tahrirlash")
async def edit_start_msg(message: Message, state: FSMContext):
    if not await has_perm(message.from_user.id, "edit_anime"):
        return
    await state.set_state(AnimeState.edit_choose_code)
    await message.answer("✏️ Tahrirlash uchun kodni yuboring:", reply_markup=cancel_kb())

@dp.message(AnimeState.edit_choose_code)
async def edit_choose_field(message: Message, state: FSMContext):
    code = message.text.strip()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT MAX(name) FROM anime WHERE code=?", (code,)) as cur:
            row = await cur.fetchone()
    if not row or not row[0] and row[0] != 0:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT COUNT(*) FROM anime WHERE code=?", (code,)) as cur:
                cnt = (await cur.fetchone())[0]
        if cnt == 0:
            await message.answer("❌ Bunday kod topilmadi", reply_markup=cancel_kb())
            return
    await state.clear()
    await message.answer(
        f"✏️ <b>{row[0] or code}</b>\nNimani o'zgartirmoqchisiz?",
        reply_markup=edit_field_kb(code), parse_mode="HTML"
    )

@dp.callback_query(F.data.startswith("edit_start:"))
async def edit_start_cb(call: CallbackQuery):
    if not await has_perm(call.from_user.id, "edit_anime"):
        await call.answer("⛔"); return
    code = call.data.split(":", 1)[1]
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT MAX(name) FROM anime WHERE code=?", (code,)) as cur:
            row = await cur.fetchone()
    await call.message.edit_text(
        f"✏️ <b>{row[0] if row else code}</b>\nNimani o'zgartirmoqchisiz?",
        reply_markup=edit_field_kb(code), parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data.startswith("edit_name:"))
async def edit_name_cb(call: CallbackQuery, state: FSMContext):
    if not await has_perm(call.from_user.id, "edit_anime"):
        await call.answer("⛔"); return
    code = call.data.split(":", 1)[1]
    await state.update_data(edit_code=code, edit_field="name")
    await state.set_state(AnimeState.edit_new_value)
    await call.message.edit_text(
        f"📝 <code>{code}</code> uchun yangi nomni yuboring:",
        reply_markup=cancel_kb(), parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data.startswith("edit_desc:"))
async def edit_desc_cb(call: CallbackQuery, state: FSMContext):
    if not await has_perm(call.from_user.id, "edit_anime"):
        await call.answer("⛔"); return
    code = call.data.split(":", 1)[1]
    await state.update_data(edit_code=code, edit_field="description")
    await state.set_state(AnimeState.edit_new_value)
    await call.message.edit_text(
        f"📝 <code>{code}</code> uchun yangi tavsifni yuboring:",
        reply_markup=cancel_kb(), parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data.startswith("edit_code:"))
async def edit_code_cb(call: CallbackQuery, state: FSMContext):
    if not await has_perm(call.from_user.id, "edit_anime"):
        await call.answer("⛔"); return
    code = call.data.split(":", 1)[1]
    await state.update_data(edit_code=code, edit_field="code")
    await state.set_state(AnimeState.edit_new_value)
    await call.message.edit_text(
        f"🔢 <code>{code}</code> uchun yangi kodni yuboring:",
        reply_markup=cancel_kb(), parse_mode="HTML"
    )
    await call.answer()

@dp.message(AnimeState.edit_new_value)
async def apply_edit(message: Message, state: FSMContext):
    data = await state.get_data()
    edit_code = data.get("edit_code")
    edit_field = data.get("edit_field")
    new_value = message.text.strip()
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                f"UPDATE anime SET {edit_field}=? WHERE code=?", (new_value, edit_code)
            )
            await db.commit()
        labels = {"name": "Nom", "description": "Tavsif", "code": "Kod"}
        await message.answer(
            f"✅ <b>{labels.get(edit_field, edit_field)}</b> o'zgartirildi!",
            parse_mode="HTML"
        )
    except Exception as e:
        await message.answer(f"❌ Xatolik: {e}")
    await state.clear()

# ================= QIDIRISH =================
@dp.message(F.text == "🔍 Qidirish")
async def search_start(message: Message, state: FSMContext):
    if not await has_perm(message.from_user.id, "search_anime"):
        return
    await state.set_state(AnimeState.search_query)
    await message.answer("🔍 Kod yoki nom bo'yicha qidiring:", reply_markup=cancel_kb())

@dp.message(AnimeState.search_query)
async def do_search(message: Message, state: FSMContext):
    query = message.text.strip()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT code, MAX(name), COUNT(*) as ep_count FROM anime "
            "WHERE code ILIKE ? OR name ILIKE ? "
            "GROUP BY code ORDER BY MIN(id) LIMIT 10",
            (f"%{query}%", f"%{query}%")
        ) as cur:
            results = await cur.fetchall()
    await state.clear()
    if not results:
        await message.answer("❌ Hech narsa topilmadi")
        return
    buttons = []
    for code, name, ep_count in results:
        buttons.append([InlineKeyboardButton(
            text=f"🎬 {name or code} | #{code} ({ep_count} qism)",
            callback_data=f"anime_info:{code}"
        )])
    await message.answer(
        f"🔍 <b>'{query}'</b> bo'yicha {len(results)} ta natija:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="HTML"
    )

# ================= BROADCAST =================
def broadcast_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Broadcast o'chirish", callback_data="broadcast_cancel")],
        [InlineKeyboardButton(text="❌ Bekor qilish", callback_data="cancel")],
    ])

@dp.message(F.text == "📢 Broadcast")
async def broadcast_start(message: Message, state: FSMContext):
    if not await has_perm(message.from_user.id, "broadcast"):
        return
    await state.set_state(AnimeState.broadcast_text)
    await message.answer(
        "📢 Barcha foydalanuvchilarga yuboriladigan xabarni yozing:\n"
        "<i>(Matn, rasm yoki video bo'lishi mumkin)</i>",
        reply_markup=broadcast_kb(), parse_mode="HTML"
    )

@dp.callback_query(F.data == "broadcast_cancel")
async def broadcast_cancel_cb(call: CallbackQuery, state: FSMContext):
    if not await has_perm(call.from_user.id, "broadcast"):
        await call.answer("⛔"); return
    await state.clear()
    await call.message.edit_text("🚫 <b>Broadcast bekor qilindi.</b>", parse_mode="HTML")
    await call.answer("Broadcast o'chirildi")

@dp.message(AnimeState.broadcast_text)
async def do_broadcast(message: Message, state: FSMContext):
    await state.clear()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id FROM users") as cur:
            all_users = await cur.fetchall()

    sent = 0
    failed = 0
    status_msg = await message.answer("📢 Broadcast boshlandi...", parse_mode="HTML")

    for (uid,) in all_users:
        try:
            if message.photo:
                await bot.send_photo(uid, message.photo[-1].file_id,
                                     caption=message.caption or "", parse_mode="HTML")
            elif message.video:
                await bot.send_video(uid, message.video.file_id,
                                     caption=message.caption or "", parse_mode="HTML")
            elif message.text:
                await bot.send_message(uid, message.text, parse_mode="HTML")
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            failed += 1

    await status_msg.edit_text(
        f"📢 <b>Broadcast tugadi!</b>\n✅ Yuborildi: {sent}\n❌ Xatolik: {failed}",
        parse_mode="HTML"
    )

# ================= FOYDALANUVCHILAR =================
@dp.message(F.text == "👥 Foydalanuvchilar")
async def users_list_msg(message: Message):
    if not await has_perm(message.from_user.id, "view_users"):
        return
    await show_users_page(message, 0, send_new=True)

async def show_users_page(message: Message, page: int, send_new=False):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM users") as cur:
            total = (await cur.fetchone())[0]
        offset = page * PAGE_SIZE
        async with db.execute(
            "SELECT user_id, username, first_name, last_seen FROM users ORDER BY last_seen DESC NULLS LAST LIMIT ? OFFSET ?",
            (PAGE_SIZE, offset)
        ) as cur:
            users_data = await cur.fetchall()
    if total == 0:
        await message.answer("👥 Foydalanuvchi yo'q")
        return
    kb = users_list_kb(users_data, page, total)
    total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    text = f"👥 <b>Foydalanuvchilar</b>\nSahifa: {page+1}/{total_pages} | Jami: {total} ta"
    if send_new:
        await message.answer(text, reply_markup=kb, parse_mode="HTML")
    else:
        await message.edit_text(text, reply_markup=kb, parse_mode="HTML")

@dp.callback_query(F.data.startswith("users_page:"))
async def users_page_cb(call: CallbackQuery):
    if not await has_perm(call.from_user.id, "view_users"):
        await call.answer("⛔"); return
    page = int(call.data.split(":")[1])
    await show_users_page(call.message, page, send_new=False)
    await call.answer()

# ================= ADMIN BOSHQARISH =================
@dp.message(F.text == "👑 Admin boshqarish")
async def admin_manage_msg(message: Message):
    if not await has_perm(message.from_user.id, "manage_admins"):
        return
    await show_admins_list(message, send_new=True)

@dp.callback_query(F.data == "admins_list")
async def admins_list_cb(call: CallbackQuery):
    if not await has_perm(call.from_user.id, "manage_admins"):
        await call.answer("⛔"); return
    await show_admins_list(call.message, send_new=False)
    await call.answer()

async def show_admins_list(message: Message, send_new=False):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT a.user_id, u.first_name, a.permissions, a.added_at "
            "FROM admins a LEFT JOIN users u ON a.user_id=u.user_id"
        ) as cur:
            admins_data = await cur.fetchall()
    kb = admin_list_kb(admins_data)
    text = f"👑 <b>Adminlar ro'yxati</b>\nJami: {len(admins_data)} ta admin"
    if send_new:
        await message.answer(text, reply_markup=kb, parse_mode="HTML")
    else:
        await message.edit_text(text, reply_markup=kb, parse_mode="HTML")

@dp.callback_query(F.data == "new_admin")
async def new_admin_cb(call: CallbackQuery, state: FSMContext):
    if not await has_perm(call.from_user.id, "manage_admins"):
        await call.answer("⛔"); return
    await state.set_state(AnimeState.add_admin_id)
    await call.message.edit_text(
        "👑 Yangi admin Telegram ID sini yuboring:\n"
        "<i>(Foydalanuvchi /start bosgan bo'lishi kerak)</i>",
        reply_markup=cancel_kb(), parse_mode="HTML"
    )
    await call.answer()

@dp.message(AnimeState.add_admin_id)
async def add_admin_get_id(message: Message, state: FSMContext):
    try:
        target_id = int(message.text.strip())
    except ValueError:
        await message.answer("❌ Faqat raqam yuboring", reply_markup=cancel_kb())
        return

    if target_id == OWNER_ID:
        await message.answer("❌ Bu allaqachon bosh admin!")
        await state.clear()
        return

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id FROM admins WHERE user_id=?", (target_id,)) as cur:
            already = await cur.fetchone()
        async with db.execute("SELECT first_name, username FROM users WHERE user_id=?", (target_id,)) as cur:
            urow = await cur.fetchone()

    if already:
        await message.answer("⚠️ Bu foydalanuvchi allaqachon admin!")
        await state.clear()
        return

    name = (urow[0] or urow[1]) if urow else f"ID:{target_id}"
    await state.update_data(target_id=target_id)
    await state.set_state(AnimeState.add_admin_perms)
    await message.answer(
        f"❓ <b>Siz haqiqatdan ham {name} ({target_id}) ni admin qoshmoqchimisiz?</b>",
        reply_markup=add_admin_confirm_kb(target_id),
        parse_mode="HTML"
    )

@dp.callback_query(F.data.startswith("admin_yes:"))
async def admin_yes_cb(call: CallbackQuery, state: FSMContext):
    if not await has_perm(call.from_user.id, "manage_admins"):
        await call.answer("⛔"); return
    target_id = int(call.data.split(":")[1])
    await state.update_data(target_id=target_id, selected_perms=[])
    await call.message.edit_text(
        "✅ Tasdiqlandi!\n\n🔐 <b>Qaysi ruxsatlarni berasiz?</b>\nTugmalarni bosib tanlang, keyin 💾 Saqlash:",
        reply_markup=permission_select_kb(target_id, []),
        parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data.startswith("perm_toggle:"))
async def perm_toggle_cb(call: CallbackQuery, state: FSMContext):
    _, target_id_str, perm = call.data.split(":")
    target_id = int(target_id_str)
    data = await state.get_data()
    selected = data.get("selected_perms", [])
    if perm in selected:
        selected.remove(perm)
    else:
        selected.append(perm)
    await state.update_data(selected_perms=selected)
    await call.message.edit_reply_markup(reply_markup=permission_select_kb(target_id, selected))
    await call.answer()

@dp.callback_query(F.data.startswith("perm_all:"))
async def perm_all_cb(call: CallbackQuery, state: FSMContext):
    target_id = int(call.data.split(":")[1])
    await state.update_data(selected_perms=list(ALL_PERMISSIONS))
    await call.message.edit_reply_markup(reply_markup=permission_select_kb(target_id, ALL_PERMISSIONS))
    await call.answer()

@dp.callback_query(F.data.startswith("perm_none:"))
async def perm_none_cb(call: CallbackQuery, state: FSMContext):
    target_id = int(call.data.split(":")[1])
    await state.update_data(selected_perms=[])
    await call.message.edit_reply_markup(reply_markup=permission_select_kb(target_id, []))
    await call.answer()

@dp.callback_query(F.data.startswith("perm_save:"))
async def perm_save_cb(call: CallbackQuery, state: FSMContext):
    if not await has_perm(call.from_user.id, "manage_admins"):
        await call.answer("⛔"); return
    target_id = int(call.data.split(":")[1])
    data = await state.get_data()
    selected = data.get("selected_perms", [])
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO admins(user_id, added_by, permissions, added_at) VALUES(?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET added_by=EXCLUDED.added_by, "
            "permissions=EXCLUDED.permissions, added_at=EXCLUDED.added_at",
            (target_id, call.from_user.id, json.dumps(selected), now)
        )
        await db.commit()

    perm_text = "\n".join(f"  ✅ {PERMISSION_LABELS[p]}" for p in selected) or "  ⬜ Hech qanday ruxsat yo'q"
    try:
        new_admin_kb = await build_admin_menu(target_id)
        await bot.send_message(
            target_id,
            f"🎉 <b>Siz admin qilindingiz!</b>\n\n🔐 Sizning ruxsatlaringiz:\n{perm_text}",
            reply_markup=new_admin_kb,
            parse_mode="HTML"
        )
    except Exception as e:
        logging.warning(f"Could not notify admin {target_id}: {e}")

    await call.message.edit_text(
        f"✅ <b>Admin qo'shildi!</b>\nID: <code>{target_id}</code>\n\nRuxsatlar:\n{perm_text}",
        parse_mode="HTML"
    )
    await state.clear()
    await call.answer()

@dp.callback_query(F.data.startswith("admin_detail:"))
async def admin_detail_cb(call: CallbackQuery):
    if not await has_perm(call.from_user.id, "manage_admins"):
        await call.answer("⛔"); return
    target_id = int(call.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT a.permissions, a.added_at, u.first_name, u.username "
            "FROM admins a LEFT JOIN users u ON a.user_id=u.user_id WHERE a.user_id=?",
            (target_id,)
        ) as cur:
            row = await cur.fetchone()
    if not row:
        await call.answer("❌ Topilmadi"); return
    perms = json.loads(row[0]) if row[0] else []
    perm_text = "\n".join(f"  ✅ {PERMISSION_LABELS[p]}" for p in perms) or "  ⬜ Yo'q"
    name = row[2] or row[3] or str(target_id)
    await call.message.edit_text(
        f"👤 <b>{name}</b> (<code>{target_id}</code>)\n"
        f"📅 Qo'shilgan: {row[1]}\n\n"
        f"🔐 Ruxsatlar:\n{perm_text}",
        reply_markup=admin_detail_kb(target_id),
        parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data.startswith("admin_edit_perms:"))
async def admin_edit_perms_cb(call: CallbackQuery, state: FSMContext):
    if not await has_perm(call.from_user.id, "manage_admins"):
        await call.answer("⛔"); return
    target_id = int(call.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT permissions FROM admins WHERE user_id=?", (target_id,)) as cur:
            row = await cur.fetchone()
    current = json.loads(row[0]) if row and row[0] else []
    await state.update_data(target_id=target_id, selected_perms=current)
    await call.message.edit_text(
        f"✏️ <b>{target_id}</b> ruxsatlarini tahrirlang:",
        reply_markup=permission_select_kb(target_id, current),
        parse_mode="HTML"
    )
    await call.answer()

@dp.callback_query(F.data.startswith("admin_remove:"))
async def admin_remove_cb(call: CallbackQuery):
    if call.from_user.id != OWNER_ID:
        await call.answer("⛔ Faqat bosh admin"); return
    target_id = int(call.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM admins WHERE user_id=?", (target_id,))
        await db.commit()
    try:
        await bot.send_message(target_id, "⚠️ Adminlikdan oldingiz.")
    except Exception:
        pass
    await call.message.edit_text(
        f"🗑 <code>{target_id}</code> adminlikdan olindi.",
        parse_mode="HTML"
    )
    await call.answer()

# ================= FOYDALANUVCHI — ANIME OLISH =================
@dp.message()
async def get_anime(message: Message):
    if not message.text:
        return
    uid = message.from_user.id
    if await is_admin(uid):
        return

    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE users SET last_seen=? WHERE user_id=?", (now, uid)
        )
        await db.commit()

    code = message.text.strip()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM anime WHERE code=?", (code,)) as cur:
            count = (await cur.fetchone())[0]

    if count == 0:
        await message.answer("❌ Kod topilmadi")
        return

    if count == 1:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT file_id, name, description, episode_num FROM anime WHERE code=?", (code,)
            ) as cur:
                row = await cur.fetchone()
        file_id, name, desc, ep_num = row
        caption = f"🎬 <b>{name or code}</b>"
        if desc:
            caption += f"\n📝 {desc}"
        await message.answer_video(file_id, caption=caption, parse_mode="HTML")
    else:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT id, episode_num, name, description FROM anime WHERE code=? ORDER BY episode_num", (code,)
            ) as cur:
                episodes = await cur.fetchall()

        anime_name = episodes[0][2] or code
        buttons = []
        for ep_id, ep_num, ep_name, ep_desc in episodes:
            label = f"📺 {ep_num}-qism"
            if ep_name:
                label += f": {ep_name}"
            buttons.append([InlineKeyboardButton(text=label, callback_data=f"watch:{ep_id}")])

        await message.answer(
            f"🎬 <b>{anime_name}</b>\n📺 Qismni tanlang:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
            parse_mode="HTML"
        )

@dp.callback_query(F.data.startswith("watch:"))
async def watch_episode_cb(call: CallbackQuery):
    ep_id = int(call.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT file_id, name, description, episode_num FROM anime WHERE id=?", (ep_id,)
        ) as cur:
            row = await cur.fetchone()
    if not row:
        await call.answer("❌ Topilmadi"); return
    file_id, name, desc, ep_num = row
    caption = f"📺 <b>{ep_num}-qism"
    if name:
        caption += f": {name}"
    caption += "</b>"
    if desc:
        caption += f"\n📝 {desc}"
    await call.message.answer_video(file_id, caption=caption, parse_mode="HTML")
    await call.answer()

# ================= ERROR HANDLER =================
@dp.errors()
async def error_handler(event):
    logging.error(f"BOT ERROR: {event.exception}")

# ================= RUN =================
async def main():
    await init_db()
    logging.info("BOT STARTED")
    try:
        await dp.start_polling(bot)
    finally:
        await aiosqlite.close_pool()

if __name__ == "__main__":
    asyncio.run(main())
