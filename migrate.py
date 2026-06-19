"""
Eski database.db (SQLite) dagi ma'lumotlarni Supabase PostgreSQL ga ko'chirish.

Ishlatish:
    1. Ushbu faylni database.db bilan bir papkaga qo'ying (yoki SQLITE_PATH ni o'zgartiring)
    2. .env faylida DATABASE_URL borligiga ishonch hosil qiling
    3. python3 migrate.py

Skript faqat bitta marta ishga tushiriladigan, xavfsiz (idempotent) tarzda
yozilgan — qayta ishga tushirsangiz ham mavjud yozuvlarni dublikat qilmaydi
(ON CONFLICT DO NOTHING/DO UPDATE ishlatiladi).
"""

import asyncio
import os
import sqlite3

import asyncpg
from dotenv import load_dotenv

load_dotenv()

SQLITE_PATH = "database.db"
DATABASE_URL = os.getenv("DATABASE_URL")


async def migrate():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL .env faylida topilmadi!")

    sconn = sqlite3.connect(SQLITE_PATH)
    sconn.row_factory = sqlite3.Row

    pool = await asyncpg.create_pool(dsn=DATABASE_URL, min_size=1, max_size=5)
    async with pool.acquire() as pg:
        # Jadvallarni yaratish (agar mavjud bo'lmasa)
        await pg.execute("""
            CREATE TABLE IF NOT EXISTS anime(
                id SERIAL PRIMARY KEY,
                code TEXT NOT NULL,
                episode_num INTEGER NOT NULL DEFAULT 1,
                name TEXT,
                description TEXT,
                file_id TEXT
            )
        """)
        await pg.execute("""
            CREATE TABLE IF NOT EXISTS users(
                user_id BIGINT PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                last_seen TEXT
            )
        """)
        await pg.execute("""
            CREATE TABLE IF NOT EXISTS admins(
                user_id BIGINT PRIMARY KEY,
                added_by BIGINT,
                permissions TEXT,
                added_at TEXT
            )
        """)
        await pg.execute("""
            CREATE TABLE IF NOT EXISTS settings(
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)

        # ---- anime ----
        rows = sconn.execute("SELECT code, episode_num, name, description, file_id FROM anime").fetchall()
        for r in rows:
            await pg.execute(
                "INSERT INTO anime(code, episode_num, name, description, file_id) VALUES($1,$2,$3,$4,$5)",
                r["code"], r["episode_num"], r["name"], r["description"], r["file_id"]
            )
        print(f"anime: {len(rows)} qator ko'chirildi")

        # ---- users ----
        rows = sconn.execute("SELECT user_id, username, first_name, last_seen FROM users").fetchall()
        for r in rows:
            await pg.execute(
                "INSERT INTO users(user_id, username, first_name, last_seen) VALUES($1,$2,$3,$4) "
                "ON CONFLICT(user_id) DO UPDATE SET username=EXCLUDED.username, "
                "first_name=EXCLUDED.first_name, last_seen=EXCLUDED.last_seen",
                r["user_id"], r["username"], r["first_name"], r["last_seen"]
            )
        print(f"users: {len(rows)} qator ko'chirildi")

        # ---- admins ----
        rows = sconn.execute("SELECT user_id, added_by, permissions, added_at FROM admins").fetchall()
        for r in rows:
            await pg.execute(
                "INSERT INTO admins(user_id, added_by, permissions, added_at) VALUES($1,$2,$3,$4) "
                "ON CONFLICT(user_id) DO UPDATE SET added_by=EXCLUDED.added_by, "
                "permissions=EXCLUDED.permissions, added_at=EXCLUDED.added_at",
                r["user_id"], r["added_by"], r["permissions"], r["added_at"]
            )
        print(f"admins: {len(rows)} qator ko'chirildi")

        # ---- settings ----
        rows = sconn.execute("SELECT key, value FROM settings").fetchall()
        for r in rows:
            await pg.execute(
                "INSERT INTO settings(key, value) VALUES($1,$2) "
                "ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",
                r["key"], r["value"]
            )
        print(f"settings: {len(rows)} qator ko'chirildi")

    await pool.close()
    sconn.close()
    print("\n✅ Migratsiya tugadi!")


if __name__ == "__main__":
    asyncio.run(migrate())
