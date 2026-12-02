"""Layer 1: crash-safe SQLite WAL state store and append-only JSONL audit trail (ADR-0003)."""

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from toldyou_broker.core import BrokerError, Side, Symbol, parse_symbol, to_decimal

SCHEMA_VERSION = 1

_DDL_V1 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    session_as_of TEXT NOT NULL,
    profile_name TEXT NOT NULL,
    profile_fingerprint TEXT NOT NULL,
    snapshot_id TEXT NOT NULL,
    decision_json TEXT NOT NULL,
    gate_passed INTEGER NOT NULL CHECK (gate_passed IN (0, 1)),
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS orders (
    intent_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    order_style TEXT NOT NULL CHECK (order_style IN ('OPG_LMT', 'MOO', 'MKT_FLATTEN')),
    requested_qty INTEGER NOT NULL CHECK (requested_qty > 0),
    filled_qty INTEGER NOT NULL DEFAULT 0 CHECK (filled_qty >= 0),
    limit_price TEXT,
    oca_group TEXT,
    ib_order_id INTEGER,
    ib_perm_id INTEGER,
    status TEXT NOT NULL CHECK (status IN (
        'JOURNALED', 'SUBMITTED', 'ACCEPTED', 'PARTIALLY_FILLED',
        'FILLED', 'CANCELLED', 'REJECTED', 'RECOVERED_ON_BOOT'
    )),
    avg_fill_price TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS protective_stops (
    symbol TEXT PRIMARY KEY,
    order_ref TEXT NOT NULL UNIQUE,
    ib_order_id INTEGER,
    ib_perm_id INTEGER,
    covered_qty INTEGER NOT NULL CHECK (covered_qty > 0),
    stop_price TEXT NOT NULL,
    oca_group TEXT,
    status TEXT NOT NULL CHECK (status IN (
        'PENDING_ENTRY_FILL', 'ACTIVE_AT_IB', 'RATCHETED_UP',
        'RESIZED_DOWN', 'CANCELLED_FOR_FULL_EXIT', 'TRIGGERED_INTRADAY'
    )),
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS fills (
    exec_id TEXT PRIMARY KEY,
    order_ref TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    shares INTEGER NOT NULL CHECK (shares > 0),
    price TEXT NOT NULL,
    commission TEXT NOT NULL,
    executed_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS positions_meta (
    symbol TEXT PRIMARY KEY,
    sector TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    entry_price TEXT NOT NULL,
    entry_session TEXT NOT NULL,
    initial_stop TEXT NOT NULL,
    current_stop TEXT NOT NULL,
    stage TEXT NOT NULL CHECK (stage IN ('entered', 'scaled_out', 'runner')),
    sessions_held INTEGER NOT NULL CHECK (sessions_held >= 0),
    highest_close TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS account_state (
    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    equity_high_water_mark TEXT NOT NULL,
    prior_close_equity TEXT NOT NULL,
    breaker_active INTEGER NOT NULL CHECK (breaker_active IN (0, 1)),
    rerisk_step INTEGER NOT NULL CHECK (rerisk_step >= 0),
    kill_switch_tier INTEGER NOT NULL DEFAULT 0 CHECK (kill_switch_tier IN (0, 1, 2, 3)),
    kill_switch_reason TEXT,
    updated_at TEXT NOT NULL
) STRICT;
"""


class StorageError(BrokerError):
    """SQLite state store or JSONL audit failure."""


class DuplicateIntentError(StorageError):
    """Attempted to journal an intent_id that already exists in ``orders``."""


class OrderStyle(StrEnum):
    OPG_LMT = "OPG_LMT"
    MOO = "MOO"
    MKT_FLATTEN = "MKT_FLATTEN"


class OrderStatus(StrEnum):
    JOURNALED = "JOURNALED"
    SUBMITTED = "SUBMITTED"
    ACCEPTED = "ACCEPTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    RECOVERED_ON_BOOT = "RECOVERED_ON_BOOT"


_ACTIVE_ORDER_STATUSES = frozenset(
    {
        OrderStatus.JOURNALED,
        OrderStatus.SUBMITTED,
        OrderStatus.ACCEPTED,
        OrderStatus.PARTIALLY_FILLED,
        OrderStatus.RECOVERED_ON_BOOT,
    }
)


class StopStatus(StrEnum):
    PENDING_ENTRY_FILL = "PENDING_ENTRY_FILL"
    ACTIVE_AT_IB = "ACTIVE_AT_IB"
    RATCHETED_UP = "RATCHETED_UP"
    RESIZED_DOWN = "RESIZED_DOWN"
    CANCELLED_FOR_FULL_EXIT = "CANCELLED_FOR_FULL_EXIT"
    TRIGGERED_INTRADAY = "TRIGGERED_INTRADAY"


_ACTIVE_STOP_STATUSES = frozenset(
    {
        StopStatus.PENDING_ENTRY_FILL,
        StopStatus.ACTIVE_AT_IB,
        StopStatus.RATCHETED_UP,
        StopStatus.RESIZED_DOWN,
    }
)


def resolve_broker_dir(explicit: Path | None = None) -> Path:
    """Resolve runtime directory (``explicit`` -> ``$TOLDYOU_BROKER_DIR`` -> default)."""
    if explicit is not None:
        return explicit.expanduser().resolve()
    env_raw = os.environ.get("TOLDYOU_BROKER_DIR")
    if env_raw:
        return Path(env_raw).expanduser().resolve()
    return (Path.home() / ".toldyou-broker").resolve()


class StoredRun(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: str = Field(min_length=1)
    session_as_of: date
    profile_name: str = Field(min_length=1)
    profile_fingerprint: str = Field(min_length=1)
    snapshot_id: str = Field(min_length=1)
    decision_json: str = Field(min_length=2)
    gate_passed: bool
    created_at: datetime


class StoredOrder(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    intent_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    symbol: Symbol
    side: Side
    order_style: OrderStyle
    requested_qty: int = Field(gt=0)
    filled_qty: int = Field(default=0, ge=0)
    limit_price: Decimal | None = Field(default=None, gt=0)
    oca_group: str | None = None
    ib_order_id: int | None = None
    ib_perm_id: int | None = None
    status: OrderStatus = OrderStatus.JOURNALED
    avg_fill_price: Decimal | None = Field(default=None, gt=0)
    last_error: str | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("symbol", mode="before")
    @classmethod
    def _sym(cls, v: object) -> Symbol:
        return parse_symbol(str(v))


class StoredProtectiveStop(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: Symbol
    order_ref: str = Field(min_length=1)
    ib_order_id: int | None = None
    ib_perm_id: int | None = None
    covered_qty: int = Field(gt=0)
    stop_price: Decimal = Field(gt=0)
    oca_group: str | None = None
    status: StopStatus
    updated_at: datetime

    @field_validator("symbol", mode="before")
    @classmethod
    def _sym(cls, v: object) -> Symbol:
        return parse_symbol(str(v))


class StoredFill(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    exec_id: str = Field(min_length=1)
    order_ref: str = Field(min_length=1)
    symbol: Symbol
    side: Side
    shares: int = Field(gt=0)
    price: Decimal = Field(gt=0)
    commission: Decimal = Field(ge=0)
    executed_at: datetime

    @field_validator("symbol", mode="before")
    @classmethod
    def _sym(cls, v: object) -> Symbol:
        return parse_symbol(str(v))


class StoredPositionMeta(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: Symbol
    sector: str = Field(min_length=1)
    quantity: int = Field(gt=0)
    entry_price: Decimal = Field(gt=0)
    entry_session: date
    initial_stop: Decimal = Field(gt=0)
    current_stop: Decimal = Field(gt=0)
    stage: Literal["entered", "scaled_out", "runner"] = "entered"
    sessions_held: int = Field(ge=0)
    highest_close: Decimal = Field(gt=0)
    updated_at: datetime

    @field_validator("symbol", mode="before")
    @classmethod
    def _sym(cls, v: object) -> Symbol:
        return parse_symbol(str(v))


class StoredAccountState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    equity_high_water_mark: Decimal = Field(gt=0)
    prior_close_equity: Decimal = Field(gt=0)
    breaker_active: bool = False
    rerisk_step: int = Field(default=0, ge=0, le=10)
    kill_switch_tier: Literal[0, 1, 2, 3] = 0
    kill_switch_reason: str | None = None
    updated_at: datetime


class AuditEvent(BaseModel):
    """Single immutable line in ``audit/YYYY-MM-DD.jsonl``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int = Field(ge=1)
    ts_utc: datetime
    event: str = Field(min_length=1)
    run_id: str | None = None
    symbol: str | None = None
    intent_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    @field_serializer("ts_utc")
    def _ser_ts(self, value: datetime) -> str:
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


class AuditLogger:
    """Append-only structured daily JSONL audit trail."""

    def __init__(self, broker_dir: Path) -> None:
        self._audit_dir = broker_dir / "audit"

    def append(
        self,
        event: str,
        details: dict[str, Any] | None = None,
        run_id: str | None = None,
        symbol: str | None = None,
        intent_id: str | None = None,
        now_utc: datetime | None = None,
    ) -> AuditEvent:
        ts = (now_utc or datetime.now(tz=UTC)).astimezone(UTC)
        self._audit_dir.mkdir(parents=True, exist_ok=True)
        path = self._audit_dir / f"{ts.date().isoformat()}.jsonl"

        next_seq = 1
        if path.exists():
            lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if lines:
                last_obj = json.loads(lines[-1])
                next_seq = int(last_obj["seq"]) + 1

        rec = AuditEvent(
            seq=next_seq,
            ts_utc=ts,
            event=event,
            run_id=run_id,
            symbol=symbol,
            intent_id=intent_id,
            details=details or {},
        )
        line = rec.model_dump_json() + "\n"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
        return rec

    def tail(self, limit: int = 20, day: date | None = None) -> list[AuditEvent]:
        if not self._audit_dir.exists() or limit <= 0:
            return []
        files = (
            [self._audit_dir / f"{day.isoformat()}.jsonl"]
            if day is not None
            else sorted(self._audit_dir.glob("*.jsonl"))
        )
        collected: list[AuditEvent] = []
        for path in reversed(files):
            if not path.exists():
                continue
            rows = [
                AuditEvent.model_validate_json(ln)
                for ln in path.read_text(encoding="utf-8").splitlines()
                if ln.strip()
            ]
            collected = rows + collected
            if len(collected) >= limit:
                break
        return collected[-limit:]


def _fmt_opt_dec(val: Decimal | None) -> str | None:
    return None if val is None else format(val, "f")


def _parse_opt_dec(raw: str | None) -> Decimal | None:
    return None if raw is None else to_decimal(raw)


class StateStore:
    """Crash-safe SQLite WAL repository for transactional broker state."""

    def __init__(self, broker_dir: Path) -> None:
        self._broker_dir = broker_dir
        self._db_path = broker_dir / "state.db"
        self._broker_dir.mkdir(parents=True, exist_ok=True)
        self._migrate()

    @property
    def db_path(self) -> Path:
        return self._db_path

    @property
    def broker_dir(self) -> Path:
        return self._broker_dir

    def has_kill_switch_file(self) -> bool:
        return (self._broker_dir / "KILL_SWITCH").exists()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self._db_path, timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = FULL;")
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 5000;")
            conn.execute("BEGIN IMMEDIATE;")
            try:
                yield conn
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
        finally:
            conn.close()

    def _migrate(self) -> None:
        conn = sqlite3.connect(self._db_path, timeout=5.0)
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = FULL;")
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.executescript(_DDL_V1)
            cur = conn.execute(
                "SELECT version FROM schema_migrations WHERE version = ?", (SCHEMA_VERSION,)
            )
            if cur.fetchone() is None:
                conn.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    (SCHEMA_VERSION, datetime.now(tz=UTC).isoformat()),
                )
            conn.commit()
        finally:
            conn.close()

    def record_run(self, run: StoredRun) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, session_as_of, profile_name, profile_fingerprint,
                    snapshot_id, decision_json, gate_passed, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET gate_passed = excluded.gate_passed
                """,
                (
                    run.run_id,
                    run.session_as_of.isoformat(),
                    run.profile_name,
                    run.profile_fingerprint,
                    run.snapshot_id,
                    run.decision_json,
                    1 if run.gate_passed else 0,
                    run.created_at.astimezone(UTC).isoformat(),
                ),
            )

    def get_run(self, run_id: str) -> StoredRun | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        return StoredRun(
            run_id=row["run_id"],
            session_as_of=date.fromisoformat(row["session_as_of"]),
            profile_name=row["profile_name"],
            profile_fingerprint=row["profile_fingerprint"],
            snapshot_id=row["snapshot_id"],
            decision_json=row["decision_json"],
            gate_passed=bool(row["gate_passed"]),
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def reserve_order(self, order: StoredOrder) -> None:
        """Atomically journal ``order`` BEFORE calling ``placeOrder``; reject duplicates."""
        try:
            with self._conn() as conn:
                conn.execute(
                    """
                    INSERT INTO orders (
                        intent_id, run_id, symbol, side, order_style, requested_qty,
                        filled_qty, limit_price, oca_group, ib_order_id, ib_perm_id,
                        status, avg_fill_price, last_error, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order.intent_id,
                        order.run_id,
                        str(order.symbol),
                        order.side.value,
                        order.order_style.value,
                        order.requested_qty,
                        order.filled_qty,
                        _fmt_opt_dec(order.limit_price),
                        order.oca_group,
                        order.ib_order_id,
                        order.ib_perm_id,
                        order.status.value,
                        _fmt_opt_dec(order.avg_fill_price),
                        order.last_error,
                        order.created_at.astimezone(UTC).isoformat(),
                        order.updated_at.astimezone(UTC).isoformat(),
                    ),
                )
        except sqlite3.IntegrityError as exc:
            if "orders.intent_id" in str(exc) or "UNIQUE" in str(exc):
                raise DuplicateIntentError(
                    f"intent_id {order.intent_id!r} is already journaled in orders"
                ) from exc
            raise StorageError(f"failed to reserve order {order.intent_id!r}: {exc}") from exc

    @staticmethod
    def _row_to_order(row: sqlite3.Row) -> StoredOrder:
        return StoredOrder(
            intent_id=row["intent_id"],
            run_id=row["run_id"],
            symbol=parse_symbol(row["symbol"]),
            side=Side(row["side"]),
            order_style=OrderStyle(row["order_style"]),
            requested_qty=row["requested_qty"],
            filled_qty=row["filled_qty"],
            limit_price=_parse_opt_dec(row["limit_price"]),
            oca_group=row["oca_group"],
            ib_order_id=row["ib_order_id"],
            ib_perm_id=row["ib_perm_id"],
            status=OrderStatus(row["status"]),
            avg_fill_price=_parse_opt_dec(row["avg_fill_price"]),
            last_error=row["last_error"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def get_order(self, intent_id: str) -> StoredOrder | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM orders WHERE intent_id = ?", (intent_id,)).fetchone()
        return None if row is None else self._row_to_order(row)

    def update_order(
        self,
        intent_id: str,
        status: OrderStatus,
        updated_at: datetime,
        filled_qty: int | None = None,
        ib_order_id: int | None = None,
        ib_perm_id: int | None = None,
        avg_fill_price: Decimal | None = None,
        last_error: str | None = None,
    ) -> StoredOrder:
        existing = self.get_order(intent_id)
        if existing is None:
            raise StorageError(f"unknown intent_id: {intent_id!r}")
        new_filled = existing.filled_qty if filled_qty is None else filled_qty
        new_ib_oid = existing.ib_order_id if ib_order_id is None else ib_order_id
        new_ib_pid = existing.ib_perm_id if ib_perm_id is None else ib_perm_id
        new_avg_px = existing.avg_fill_price if avg_fill_price is None else avg_fill_price
        new_err = existing.last_error if last_error is None else last_error
        ts = updated_at.astimezone(UTC).isoformat()

        with self._conn() as conn:
            conn.execute(
                """
                UPDATE orders
                SET status = ?, filled_qty = ?, ib_order_id = ?, ib_perm_id = ?,
                    avg_fill_price = ?, last_error = ?, updated_at = ?
                WHERE intent_id = ?
                """,
                (
                    status.value,
                    new_filled,
                    new_ib_oid,
                    new_ib_pid,
                    _fmt_opt_dec(new_avg_px),
                    new_err,
                    ts,
                    intent_id,
                ),
            )
        updated = self.get_order(intent_id)
        assert updated is not None
        return updated

    def list_orders(
        self, run_id: str | None = None, active_only: bool = False
    ) -> list[StoredOrder]:
        query = "SELECT * FROM orders"
        params: list[object] = []
        if run_id is not None:
            query += " WHERE run_id = ?"
            params.append(run_id)
        query += " ORDER BY created_at ASC, intent_id ASC"
        with self._conn() as conn:
            rows = conn.execute(query, params).fetchall()
        orders = [self._row_to_order(r) for r in rows]
        if active_only:
            orders = [o for o in orders if o.status in _ACTIVE_ORDER_STATUSES]
        return orders

    def upsert_protective_stop(self, stop: StoredProtectiveStop) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO protective_stops (
                    symbol, order_ref, ib_order_id, ib_perm_id,
                    covered_qty, stop_price, oca_group, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    order_ref = excluded.order_ref,
                    ib_order_id = excluded.ib_order_id,
                    ib_perm_id = excluded.ib_perm_id,
                    covered_qty = excluded.covered_qty,
                    stop_price = excluded.stop_price,
                    oca_group = excluded.oca_group,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    str(stop.symbol),
                    stop.order_ref,
                    stop.ib_order_id,
                    stop.ib_perm_id,
                    stop.covered_qty,
                    format(stop.stop_price, "f"),
                    stop.oca_group,
                    stop.status.value,
                    stop.updated_at.astimezone(UTC).isoformat(),
                ),
            )

    @staticmethod
    def _row_to_stop(row: sqlite3.Row) -> StoredProtectiveStop:
        return StoredProtectiveStop(
            symbol=parse_symbol(row["symbol"]),
            order_ref=row["order_ref"],
            ib_order_id=row["ib_order_id"],
            ib_perm_id=row["ib_perm_id"],
            covered_qty=row["covered_qty"],
            stop_price=to_decimal(row["stop_price"]),
            oca_group=row["oca_group"],
            status=StopStatus(row["status"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def get_protective_stop(self, symbol: Symbol) -> StoredProtectiveStop | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM protective_stops WHERE symbol = ?", (str(symbol),)
            ).fetchone()
        return None if row is None else self._row_to_stop(row)

    def list_protective_stops(self, active_only: bool = False) -> list[StoredProtectiveStop]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM protective_stops ORDER BY symbol ASC").fetchall()
        stops = [self._row_to_stop(r) for r in rows]
        if active_only:
            stops = [s for s in stops if s.status in _ACTIVE_STOP_STATUSES]
        return stops

    def delete_protective_stop(self, symbol: Symbol) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM protective_stops WHERE symbol = ?", (str(symbol),))

    def record_fill(self, fill: StoredFill) -> bool:
        """Insert execution fill if ``exec_id`` is unseen; return ``False`` on replay duplicate."""
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO fills (
                    exec_id, order_ref, symbol, side, shares, price, commission, executed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fill.exec_id,
                    fill.order_ref,
                    str(fill.symbol),
                    fill.side.value,
                    fill.shares,
                    format(fill.price, "f"),
                    format(fill.commission, "f"),
                    fill.executed_at.astimezone(UTC).isoformat(),
                ),
            )
            return cur.rowcount == 1

    def list_fills(self, symbol: Symbol | None = None) -> list[StoredFill]:
        query = "SELECT * FROM fills"
        params: list[object] = []
        if symbol is not None:
            query += " WHERE symbol = ?"
            params.append(str(symbol))
        query += " ORDER BY executed_at ASC, exec_id ASC"
        with self._conn() as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            StoredFill(
                exec_id=r["exec_id"],
                order_ref=r["order_ref"],
                symbol=parse_symbol(r["symbol"]),
                side=Side(r["side"]),
                shares=r["shares"],
                price=to_decimal(r["price"]),
                commission=to_decimal(r["commission"]),
                executed_at=datetime.fromisoformat(r["executed_at"]),
            )
            for r in rows
        ]

    def upsert_position_meta(self, meta: StoredPositionMeta) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO positions_meta (
                    symbol, sector, quantity, entry_price, entry_session,
                    initial_stop, current_stop, stage, sessions_held, highest_close, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    sector = excluded.sector,
                    quantity = excluded.quantity,
                    entry_price = excluded.entry_price,
                    entry_session = excluded.entry_session,
                    initial_stop = excluded.initial_stop,
                    current_stop = excluded.current_stop,
                    stage = excluded.stage,
                    sessions_held = excluded.sessions_held,
                    highest_close = excluded.highest_close,
                    updated_at = excluded.updated_at
                """,
                (
                    str(meta.symbol),
                    meta.sector,
                    meta.quantity,
                    format(meta.entry_price, "f"),
                    meta.entry_session.isoformat(),
                    format(meta.initial_stop, "f"),
                    format(meta.current_stop, "f"),
                    meta.stage,
                    meta.sessions_held,
                    format(meta.highest_close, "f"),
                    meta.updated_at.astimezone(UTC).isoformat(),
                ),
            )

    @staticmethod
    def _row_to_pos(row: sqlite3.Row) -> StoredPositionMeta:
        return StoredPositionMeta(
            symbol=parse_symbol(row["symbol"]),
            sector=row["sector"],
            quantity=row["quantity"],
            entry_price=to_decimal(row["entry_price"]),
            entry_session=date.fromisoformat(row["entry_session"]),
            initial_stop=to_decimal(row["initial_stop"]),
            current_stop=to_decimal(row["current_stop"]),
            stage=row["stage"],
            sessions_held=row["sessions_held"],
            highest_close=to_decimal(row["highest_close"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def get_position_meta(self, symbol: Symbol) -> StoredPositionMeta | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM positions_meta WHERE symbol = ?", (str(symbol),)
            ).fetchone()
        return None if row is None else self._row_to_pos(row)

    def list_positions_meta(self) -> list[StoredPositionMeta]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM positions_meta ORDER BY symbol ASC").fetchall()
        return [self._row_to_pos(r) for r in rows]

    def delete_position_meta(self, symbol: Symbol) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM positions_meta WHERE symbol = ?", (str(symbol),))

    def get_account_state(self) -> StoredAccountState | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM account_state WHERE singleton_id = 1").fetchone()
        if row is None:
            return None
        return StoredAccountState(
            equity_high_water_mark=to_decimal(row["equity_high_water_mark"]),
            prior_close_equity=to_decimal(row["prior_close_equity"]),
            breaker_active=bool(row["breaker_active"]),
            rerisk_step=row["rerisk_step"],
            kill_switch_tier=row["kill_switch_tier"],
            kill_switch_reason=row["kill_switch_reason"],
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def save_account_state(self, state: StoredAccountState) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO account_state (
                    singleton_id, equity_high_water_mark, prior_close_equity,
                    breaker_active, rerisk_step, kill_switch_tier, kill_switch_reason, updated_at
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(singleton_id) DO UPDATE SET
                    equity_high_water_mark = excluded.equity_high_water_mark,
                    prior_close_equity = excluded.prior_close_equity,
                    breaker_active = excluded.breaker_active,
                    rerisk_step = excluded.rerisk_step,
                    kill_switch_tier = excluded.kill_switch_tier,
                    kill_switch_reason = excluded.kill_switch_reason,
                    updated_at = excluded.updated_at
                """,
                (
                    format(state.equity_high_water_mark, "f"),
                    format(state.prior_close_equity, "f"),
                    1 if state.breaker_active else 0,
                    state.rerisk_step,
                    state.kill_switch_tier,
                    state.kill_switch_reason,
                    state.updated_at.astimezone(UTC).isoformat(),
                ),
            )

    def init_or_get_account_state(
        self, initial_equity: Decimal, now_utc: datetime
    ) -> StoredAccountState:
        current = self.get_account_state()
        if current is not None:
            return current
        fresh = StoredAccountState(
            equity_high_water_mark=initial_equity,
            prior_close_equity=initial_equity,
            updated_at=now_utc.astimezone(UTC),
        )
        self.save_account_state(fresh)
        return fresh

    def set_kill_switch(
        self, tier: Literal[0, 1, 2, 3], reason: str | None, now_utc: datetime
    ) -> StoredAccountState:
        current = self.get_account_state()
        if current is None:
            raise StorageError("account_state must be initialized before setting kill switch")
        updated = current.model_copy(
            update={
                "kill_switch_tier": tier,
                "kill_switch_reason": reason,
                "updated_at": now_utc.astimezone(UTC),
            }
        )
        self.save_account_state(updated)
        return updated


__all__ = [
    "SCHEMA_VERSION",
    "AuditEvent",
    "AuditLogger",
    "DuplicateIntentError",
    "OrderStatus",
    "OrderStyle",
    "StateStore",
    "StopStatus",
    "StorageError",
    "StoredAccountState",
    "StoredFill",
    "StoredOrder",
    "StoredPositionMeta",
    "StoredProtectiveStop",
    "StoredRun",
    "resolve_broker_dir",
]
