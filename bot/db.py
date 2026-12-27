"""Хранение клиентов, их статусов и истории диалогов в SQLite (aiosqlite)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import aiosqlite

STATUSES: tuple[str, ...] = ("new", "active", "warm", "closed")
# Статусы клиентов, которым можно отправлять автоматическое касание.
FOLLOWUP_STATUSES: tuple[str, ...] = ("new", "active")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    user_id         INTEGER PRIMARY KEY,
    username        TEXT,
    full_name       TEXT,
    status          TEXT NOT NULL DEFAULT 'new'
                    CHECK (status IN ('new', 'active', 'warm', 'closed')),
    created_at      TEXT NOT NULL,
    last_contact_at TEXT NOT NULL,
    followup_sent   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES clients(user_id) ON DELETE CASCADE,
    role       TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_user ON messages(user_id, id);
CREATE INDEX IF NOT EXISTS idx_clients_status ON clients(status);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def from_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass(slots=True)
class Client:
    user_id: int
    username: str | None
    full_name: str | None
    status: str
    created_at: datetime
    last_contact_at: datetime
    followup_sent: bool

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "Client":
        return cls(
            user_id=row["user_id"],
            username=row["username"],
            full_name=row["full_name"],
            status=row["status"],
            created_at=from_iso(row["created_at"]),
            last_contact_at=from_iso(row["last_contact_at"]),
            followup_sent=bool(row["followup_sent"]),
        )


class Database:
    """Тонкая обёртка над одним соединением aiosqlite."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._conn: aiosqlite.Connection | None = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("База данных не инициализирована: вызовите init()")
        return self._conn

    async def init(self) -> None:
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA foreign_keys = ON")
        await self._conn.execute("PRAGMA journal_mode = WAL")
        await self._conn.executescript(_SCHEMA)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    # ---------- clients ----------

    async def upsert_client(
        self,
        user_id: int,
        username: str | None,
        full_name: str | None,
        *,
        now: datetime | None = None,
    ) -> Client:
        """Создаёт клиента со статусом new или обновляет его имя и username."""
        ts = to_iso(now or utcnow())
        await self.conn.execute(
            """
            INSERT INTO clients (user_id, username, full_name, status, created_at, last_contact_at)
            VALUES (?, ?, ?, 'new', ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                full_name = excluded.full_name
            """,
            (user_id, username, full_name, ts, ts),
        )
        await self.conn.commit()
        client = await self.get_client(user_id)
        assert client is not None
        return client

    async def get_client(self, user_id: int) -> Client | None:
        async with self.conn.execute("SELECT * FROM clients WHERE user_id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
        return Client.from_row(row) if row else None

    async def set_status(self, user_id: int, status: str) -> None:
        if status not in STATUSES:
            raise ValueError(f"Неизвестный статус: {status!r}. Допустимые: {', '.join(STATUSES)}")
        await self.conn.execute("UPDATE clients SET status = ? WHERE user_id = ?", (status, user_id))
        await self.conn.commit()

    async def touch_client(self, user_id: int, *, now: datetime | None = None) -> None:
        """Клиент написал: обновляем время контакта, переводим в active и сбрасываем флаг касания."""
        await self.conn.execute(
            """
            UPDATE clients
            SET last_contact_at = ?, status = 'active', followup_sent = 0
            WHERE user_id = ?
            """,
            (to_iso(now or utcnow()), user_id),
        )
        await self.conn.commit()

    async def list_clients(self, status: str | None = None, limit: int = 50) -> list[Client]:
        if status is not None and status not in STATUSES:
            raise ValueError(f"Неизвестный статус: {status!r}. Допустимые: {', '.join(STATUSES)}")
        if status is None:
            query = "SELECT * FROM clients ORDER BY last_contact_at DESC LIMIT ?"
            params: tuple = (limit,)
        else:
            query = "SELECT * FROM clients WHERE status = ? ORDER BY last_contact_at DESC LIMIT ?"
            params = (status, limit)
        async with self.conn.execute(query, params) as cur:
            rows = await cur.fetchall()
        return [Client.from_row(r) for r in rows]

    async def count_by_status(self) -> dict[str, int]:
        counts = {s: 0 for s in STATUSES}
        async with self.conn.execute("SELECT status, COUNT(*) AS n FROM clients GROUP BY status") as cur:
            for row in await cur.fetchall():
                counts[row["status"]] = row["n"]
        return counts

    async def broadcast_recipients(self) -> list[int]:
        """Получатели рассылки: активные клиенты."""
        async with self.conn.execute(
            "SELECT user_id FROM clients WHERE status = 'active' ORDER BY user_id"
        ) as cur:
            rows = await cur.fetchall()
        return [r["user_id"] for r in rows]

    async def followup_candidates(
        self,
        delay_hours: float,
        *,
        now: datetime | None = None,
    ) -> list[Client]:
        """Клиенты new/active, которые молчат дольше delay_hours и ещё не получали касание."""
        threshold = to_iso((now or utcnow()) - timedelta(hours=delay_hours))
        placeholders = ",".join("?" for _ in FOLLOWUP_STATUSES)
        async with self.conn.execute(
            f"""
            SELECT * FROM clients
            WHERE status IN ({placeholders})
              AND followup_sent = 0
              AND last_contact_at <= ?
            ORDER BY last_contact_at, user_id
            """,
            (*FOLLOWUP_STATUSES, threshold),
        ) as cur:
            rows = await cur.fetchall()
        return [Client.from_row(r) for r in rows]

    async def mark_followup_sent(self, user_id: int) -> None:
        """Касание отправлено: followup_sent = 1, статус warm."""
        await self.conn.execute(
            "UPDATE clients SET followup_sent = 1, status = 'warm' WHERE user_id = ?",
            (user_id,),
        )
        await self.conn.commit()

    # ---------- messages ----------

    async def add_message(
        self,
        user_id: int,
        role: str,
        content: str,
        *,
        now: datetime | None = None,
    ) -> None:
        if role not in ("user", "assistant"):
            raise ValueError(f"Недопустимая роль сообщения: {role!r}")
        await self.conn.execute(
            "INSERT INTO messages (user_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (user_id, role, content, to_iso(now or utcnow())),
        )
        await self.conn.commit()

    async def get_history(self, user_id: int, limit: int = 20) -> list[dict[str, str]]:
        """Последние limit сообщений диалога в хронологическом порядке."""
        async with self.conn.execute(
            """
            SELECT role, content FROM (
                SELECT id, role, content FROM messages
                WHERE user_id = ?
                ORDER BY id DESC
                LIMIT ?
            ) ORDER BY id
            """,
            (user_id, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [{"role": r["role"], "content": r["content"]} for r in rows]

    async def clear_history(self, user_id: int) -> None:
        await self.conn.execute("DELETE FROM messages WHERE user_id = ?", (user_id,))
        await self.conn.commit()
