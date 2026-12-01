# ADR-0003: Persist transactional execution state in SQLite WAL plus JSONL audit logs

- **Status:** Accepted
- **Date:** 2026-12-01

## Context

Unlike `ToldYou-Brain` (which scans immutable columnar Parquet snapshots), `ToldYou-Broker`
performs small, crash-critical ACID state transitions: journaling an `intent_id` *before* calling
`placeOrder()`, recording IB `orderId`/`permId` mappings, tracking position entry metadata
(`entry_session`, `initial_stop`, `stage`, `sessions_held`, `highest_close`), and latching the kill
switch.

## Decision

Use Python's built-in **`sqlite3`** configured with `PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON;`
at `$TOLDYOU_BROKER_DIR/state.db` (`STRICT` tables), paired with an append-only human-readable
daily audit log at `$TOLDYOU_BROKER_DIR/audit/YYYY-MM-DD.jsonl`.

## Consequences

- Zero external database server (no Postgres or Redis daemon to babysit on macOS).
- Atomic `UNIQUE(intent_id)` pre-send journaling guarantees crash-safe idempotency.
- Every state mutation has both a queryable SQL row and an immutable chronological JSONL record.

## Alternatives considered

- **Parquet files (like `ToldYou-Brain`):** Great for analytical scans, wrong for row-level ACID
  pre-send locks.
- **PostgreSQL:** Operational overkill for a single-writer once-daily equity daemon.
