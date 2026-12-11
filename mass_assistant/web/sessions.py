"""Store website visitor ownership, quotas, and synthetic sign-in in PostgreSQL."""

import hmac
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass
from ipaddress import IPv6Address, ip_address, ip_network
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException

from mass_assistant.auth import _lock_thread, _new_session, hash_password
from mass_assistant.sql.database import connect

DAILY_LIMIT = 20
_IP_DAILY_LIMIT = 100
_LOGIN_HOURLY_LIMIT = 8
_IP_LOGIN_HOURLY_LIMIT = 30
_IP_VISITOR_HOURLY_LIMIT = 60
_VISITOR_FIELDS = "id, thread_id, resident_id, pending_receipt, access_digest"
_SCHEMA = """
CREATE SEQUENCE IF NOT EXISTS web_demo_identity_seq;
CREATE TABLE IF NOT EXISTS web_visitors (
    id UUID PRIMARY KEY,
    token_digest TEXT NOT NULL UNIQUE,
    thread_id TEXT UNIQUE,
    resident_id TEXT REFERENCES residents(resident_id),
    demo_resident_id TEXT UNIQUE REFERENCES residents(resident_id),
    pending_receipt TEXT REFERENCES renewal_drafts(draft_id),
    access_digest TEXT,
    expires_at TIMESTAMPTZ NOT NULL DEFAULT (CURRENT_TIMESTAMP + INTERVAL '7 days')
);
CREATE TABLE IF NOT EXISTS web_rate_limits (
    bucket TEXT NOT NULL,
    subject TEXT NOT NULL,
    window_started_at TIMESTAMP NOT NULL,
    used INTEGER NOT NULL DEFAULT 0 CHECK (used >= 0),
    PRIMARY KEY (bucket, subject, window_started_at)
);
"""


@dataclass(frozen=True)
class Visitor:
    id: UUID
    thread_id: str | None
    resident_id: str | None
    pending_receipt: str | None
    access_digest: str | None


class _LimitReached(Exception):
    pass


class VisitorStore:
    def __init__(self, database_url: str, secret: str):
        self.database_url = database_url
        self.secret = secret.encode()

    async def _connect(self, *, autocommit=False):
        return await psycopg.AsyncConnection.connect(
            self.database_url, row_factory=dict_row, connect_timeout=10, autocommit=autocommit,
        )

    def _digest(self, purpose: str, value: str) -> str:
        return hmac.digest(self.secret, f"{purpose}:{value}".encode(), "sha256").hex()

    def _ip_digest(self, address: str) -> str:
        try:
            parsed = ip_address(address)
            if isinstance(parsed, IPv6Address):
                parsed = parsed.ipv4_mapped or ip_network(f"{parsed}/64", strict=False).network_address
            subject = str(parsed)
        except ValueError:
            subject = "unknown"
        return self._digest("ip", subject)

    @staticmethod
    def _visitor(row) -> Visitor:
        if row is None:
            raise HTTPException(401, "Your demo session expired. Reload the page to continue.")
        return Visitor(**row)

    async def initialize(self):
        async with await self._connect() as connection:
            await connection.execute("SELECT pg_advisory_xact_lock(hashtextextended('project-l-web-schema', 0))")
            await connection.execute(_SCHEMA)
            await connection.execute(
                "DELETE FROM web_rate_limits WHERE window_started_at < "
                "(CURRENT_TIMESTAMP AT TIME ZONE 'UTC') - INTERVAL '7 days'"
            )

    async def lookup(self, token: str) -> Visitor | None:
        if not isinstance(token, str) or not token or len(token) > 256:
            return None
        async with await self._connect() as connection:
            cursor = await connection.execute(
                f"SELECT {_VISITOR_FIELDS} FROM web_visitors "
                "WHERE token_digest = %s AND expires_at > CURRENT_TIMESTAMP",
                (self._digest("visitor", token),),
            )
            row = await cursor.fetchone()
        return Visitor(**row) if row else None

    async def create(self, client_ip: str) -> tuple[Visitor, str]:
        token = secrets.token_urlsafe(32)
        try:
            async with await self._connect() as connection:
                await self._consume(connection, "visitor-ip", self._ip_digest(client_ip), "hour", _IP_VISITOR_HOURLY_LIMIT)
                cursor = await connection.execute(
                    "INSERT INTO web_visitors (id, token_digest) VALUES (%s, %s) "
                    f"RETURNING {_VISITOR_FIELDS}",
                    (uuid4(), self._digest("visitor", token)),
                )
                return self._visitor(await cursor.fetchone()), token
        except _LimitReached:
            raise HTTPException(429, "Too many demo sessions were started. Try again later.") from None

    @asynccontextmanager
    async def lock(self, visitor: Visitor):
        # This connection only owns the advisory lock. Keep database transactions
        # short even while an assistant response is in progress.
        async with await self._connect(autocommit=True) as connection:
            cursor = await connection.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS acquired",
                (f"project-l-web-visitor:{visitor.id}",),
            )
            if not (await cursor.fetchone())["acquired"]:
                raise HTTPException(409, "Another request is in progress for this demo session.")
            cursor = await connection.execute(
                f"SELECT {_VISITOR_FIELDS} FROM web_visitors WHERE id = %s AND expires_at > CURRENT_TIMESTAMP",
                (visitor.id,),
            )
            # Closing the connection releases the lock on success or cancellation.
            yield self._visitor(await cursor.fetchone())

    @staticmethod
    async def _consume(connection, bucket: str, subject: str, unit: str, limit: int):
        cursor = await connection.execute(
            "INSERT INTO web_rate_limits (bucket, subject, window_started_at, used) "
            "VALUES (%s, %s, date_trunc(%s, CURRENT_TIMESTAMP AT TIME ZONE 'UTC'), 1) "
            "ON CONFLICT (bucket, subject, window_started_at) DO UPDATE "
            "SET used = web_rate_limits.used + 1 WHERE web_rate_limits.used < %s RETURNING used",
            (bucket, subject, unit, limit),
        )
        if await cursor.fetchone() is None:
            raise _LimitReached

    async def _consume_pair(self, kind: str, visitor: Visitor, client_ip: str, unit: str, limits: tuple[int, int]):
        try:
            async with await self._connect() as connection:
                await self._consume(connection, kind, str(visitor.id), unit, limits[0])
                await self._consume(connection, f"{kind}-ip", self._ip_digest(client_ip), unit, limits[1])
        except _LimitReached:
            return False
        return True

    async def consume_message(self, visitor: Visitor, client_ip: str) -> bool:
        return await self._consume_pair("message", visitor, client_ip, "day", (DAILY_LIMIT, _IP_DAILY_LIMIT))

    async def consume_login(self, visitor: Visitor, client_ip: str) -> bool:
        return await self._consume_pair("login", visitor, client_ip, "hour", (_LOGIN_HOURLY_LIMIT, _IP_LOGIN_HOURLY_LIMIT))

    async def remaining(self, visitor: Visitor) -> int:
        async with await self._connect() as connection:
            cursor = await connection.execute(
                "SELECT used FROM web_rate_limits WHERE bucket = 'message' AND subject = %s "
                "AND window_started_at = date_trunc('day', CURRENT_TIMESTAMP AT TIME ZONE 'UTC')",
                (str(visitor.id),),
            )
            row = await cursor.fetchone()
        return max(0, DAILY_LIMIT - row["used"]) if row else DAILY_LIMIT

    async def _update(self, visitor: Visitor, assignments: str, values: tuple = ()):
        async with await self._connect() as connection:
            cursor = await connection.execute(
                f"UPDATE web_visitors SET {assignments} WHERE id = %s RETURNING {_VISITOR_FIELDS}",
                (*values, visitor.id),
            )
            return self._visitor(await cursor.fetchone())

    async def set_thread(self, visitor: Visitor, thread_id: str) -> Visitor:
        return await self._update(visitor, "thread_id = %s", (thread_id,))

    async def rotate_thread(self, visitor: Visitor) -> Visitor:
        return await self._update(visitor, "thread_id = NULL, resident_id = NULL, pending_receipt = NULL")

    async def set_resident(self, visitor: Visitor, resident_id: str) -> Visitor:
        return await self._update(visitor, "resident_id = %s, pending_receipt = NULL", (resident_id,))

    async def set_pending_receipt(self, visitor: Visitor, draft_id: str) -> Visitor:
        async with await self._connect() as connection:
            cursor = await connection.execute(
                "UPDATE web_visitors SET pending_receipt = %s WHERE id = %s AND EXISTS "
                "(SELECT 1 FROM renewal_drafts WHERE draft_id = %s AND resident_id = web_visitors.resident_id) "
                f"RETURNING {_VISITOR_FIELDS}",
                (draft_id, visitor.id, draft_id),
            )
            row = await cursor.fetchone()
        if row is None:
            raise HTTPException(409, "This review is no longer pending. Reload to see its status.")
        return self._visitor(row)

    async def authorize(self, visitor: Visitor, access_digest: str) -> Visitor:
        return await self._update(visitor, "access_digest = %s", (access_digest,))

    async def provision_demo(self, visitor: Visitor) -> Visitor:
        return await run_in_threadpool(self._provision_demo, visitor)

    def _provision_demo(self, visitor: Visitor) -> Visitor:
        with connect(self.database_url) as connection:
            current = connection.execute(
                "SELECT thread_id, resident_id, demo_resident_id FROM web_visitors "
                "WHERE id = %s AND expires_at > CURRENT_TIMESTAMP FOR UPDATE",
                (visitor.id,),
            ).fetchone()
            if not current or not current["thread_id"] or current["thread_id"] != visitor.thread_id:
                raise HTTPException(409, "This demo session changed. Reload to continue.")
            if current["resident_id"]:
                return self._visitor(connection.execute(
                    f"SELECT {_VISITOR_FIELDS} FROM web_visitors WHERE id = %s", (visitor.id,),
                ).fetchone())
            thread_id = current["thread_id"]
            _lock_thread(connection, thread_id)
            resident_id = current["demo_resident_id"] or self._create_demo_profile(connection)
            connection.execute(
                "UPDATE login_requests SET expires_at = CURRENT_TIMESTAMP "
                "WHERE thread_id = %s AND completed_at IS NULL",
                (thread_id,),
            )
            _new_session(connection, resident_id, thread_id, 3600)
            row = connection.execute(
                "UPDATE web_visitors SET resident_id = %s, demo_resident_id = %s, pending_receipt = NULL "
                f"WHERE id = %s RETURNING {_VISITOR_FIELDS}",
                (resident_id, resident_id, visitor.id),
            ).fetchone()
            return self._visitor(row)

    @staticmethod
    def _create_demo_profile(connection) -> str:
        number = connection.execute("SELECT nextval('web_demo_identity_seq')").fetchone()["nextval"]
        resident_id = f"RWEB{number}"
        email = f"web-demo-{number}@example.test"
        resident = connection.execute(
            "INSERT INTO residents (resident_id, full_name, date_of_birth, mailing_address, email) "
            "SELECT %s, full_name, date_of_birth, mailing_address, %s FROM residents WHERE resident_id = 'R001' "
            "RETURNING resident_id",
            (resident_id, email),
        ).fetchone()
        # Keep the original happy-path profile even after someone renews R001.
        license_record = connection.execute(
            "INSERT INTO licenses (license_id, resident_id, license_number, license_class, status, expires_on, renewal_channel) "
            "SELECT %s, %s, %s, 'D', 'active', (value::date + 14)::text, 'online' "
            "FROM demo_metadata WHERE key = 'demo_date' RETURNING license_id",
            (f"LICWEB{number}", resident_id, f"DEMO-WEB-{number}"),
        ).fetchone()
        if not resident or not license_record:
            raise HTTPException(503, "The demo profile is temporarily unavailable.")
        connection.execute(
            "INSERT INTO app_users (email, resident_id, password_hash) VALUES (%s, %s, %s)",
            (email, resident_id, hash_password(secrets.token_urlsafe(32))),
        )
        return resident_id
