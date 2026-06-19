"""
aiosqlite -> asyncpg (PostgreSQL / Supabase) moslashtiruvchi qatlam (shim).

Botning asosiy kodi `aiosqlite` uslubida yozilgan:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT ... WHERE x=?", (val,)) as cur:
            row = await cur.fetchone()
        await db.execute("INSERT ... VALUES(?,?)", (a, b))
        await db.commit()

Ushbu modul xuddi shu API'ni taqdim etadi, lekin orqa fonda asyncpg pool
orqali PostgreSQL (Supabase) bilan ishlaydi. Shu sababli asosiy bot
faylida deyarli hech narsani qayta yozish shart emas — faqat
`import aiosqlite` o'rniga `import pgdb as aiosqlite` qilinadi va
ulanish DB_PATH fayl emas, balki DATABASE_URL orqali amalga oshiriladi.
"""

import asyncpg

_pool: asyncpg.Pool | None = None


async def init_pool(dsn: str, min_size: int = 1, max_size: int = 10):
    """Pool yaratish — bot ishga tushganda bir marta chaqiriladi.

    statement_cache_size=0 — Supabase/pgbouncer transaction-mode pooler
    (6543-port) 'prepared statements'ni qo'llab-quvvatlamaydi, shuning
    uchun bu keshni o'chirib qo'yamiz, aks holda
    'DuplicatePreparedStatementError' xatosi chiqadi.
    """
    global _pool
    _pool = await asyncpg.create_pool(
        dsn=dsn, min_size=min_size, max_size=max_size,
        statement_cache_size=0,
    )
    return _pool


async def close_pool():
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("DB pool hali ishga tushirilmagan. init_pool() ni chaqiring.")
    return _pool


def _convert_query(query: str) -> str:
    """SQLite uslubidagi '?' placeholderlarni Postgres '$1, $2, ...' ga aylantiradi."""
    if "?" not in query:
        return query
    parts = query.split("?")
    out = parts[0]
    for i, part in enumerate(parts[1:], start=1):
        out += f"${i}" + part
    return out


class _Cursor:
    """aiosqlite.Cursor ga o'xshash obyekt: ham awaitable, ham async context manager."""

    __slots__ = ("_con", "_query", "_params", "_rows")

    def __init__(self, con: asyncpg.Connection, query: str, params):
        self._con = con
        self._query = query
        self._params = tuple(params) if params else ()
        self._rows = None

    async def _run(self):
        q = _convert_query(self._query)
        self._rows = await self._con.fetch(q, *self._params)
        return self

    def __await__(self):
        return self._run().__await__()

    async def __aenter__(self):
        await self._run()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def fetchone(self):
        if self._rows:
            return tuple(self._rows[0])
        return None

    async def fetchall(self):
        if self._rows is None:
            return []
        return [tuple(r) for r in self._rows]


class _Connection:
    """aiosqlite.Connection ga o'xshash wrapper."""

    __slots__ = ("_con",)

    def __init__(self, con: asyncpg.Connection):
        self._con = con

    def execute(self, query: str, params=()):
        return _Cursor(self._con, query, params)

    async def executemany(self, query: str, seq_of_params):
        q = _convert_query(query)
        await self._con.executemany(q, [tuple(p) for p in seq_of_params])

    async def commit(self):
        # Postgres'da har bir so'rov avtomatik commit qilinadi (autocommit holatida),
        # shuning uchun bu yerda hech narsa qilish shart emas.
        pass


class _ConnectionContextManager:
    __slots__ = ("_raw_con",)

    def __init__(self):
        self._raw_con = None

    async def __aenter__(self) -> _Connection:
        pool = get_pool()
        self._raw_con = await pool.acquire()
        return _Connection(self._raw_con)

    async def __aexit__(self, exc_type, exc, tb):
        pool = get_pool()
        await pool.release(self._raw_con)
        return False


def connect(_db_path_ignored: str = None) -> _ConnectionContextManager:
    """aiosqlite.connect(DB_PATH) o'rnini bosadi. Argument e'tiborga olinmaydi —
    ulanish DATABASE_URL orqali yaratilgan pool'dan olinadi."""
    return _ConnectionContextManager()
