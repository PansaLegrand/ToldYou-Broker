# Developer Handover & Concrete Implementation Spec (Phases 1–6)

This document is the **zero-ambiguity engineering blueprint** for developers picking up
`ToldYou-Broker` after Phase 0. Together with [architecture.md](architecture.md),
[contracts.md](contracts.md), and [safety.md](safety.md), it specifies exact SQLite DDL schemas,
position metadata transitions, `ib_async` order field mappings, IB error handling, and cross-repo
build sequencing so an incoming team never has to guess.

---

## 1. Cross-repo build order (`ToldYou-Brain` ↔ `ToldYou-Broker`)

Build in this exact sequence so every stage is immediately testable end-to-end:

| Step | Repo | Milestone | Deliverable & Verification Command |
| --- | --- | --- | --- |
| **1** | `ToldYou-Brain` | Phase `6.1` | Bump `contracts/` to `v0.2` + `uv run toldyou schema export --out <dir>` |
| **2** | `ToldYou-Brain` | Phase `6.2–6.3` | `uv run toldyou serve --profile profiles/core70-wise.toml` (`GET /v1/health`, `POST /v1/ingest`, `POST /v1/decisions`, `GET /v1/decisions/{run_id}`) |
| **3** | `ToldYou-Broker` | Phase `1` | `storage/` SQLite `WAL` (`state.db`) + JSONL audit writer (`toldyou-broker status`) |
| **4** | `ToldYou-Broker` | Phase `2` | `brain_client/` + pure 12-rule `safety/` (`evaluate_safety_gate`) + golden `v0.2` schema test |
| **5** | `ToldYou-Broker` | Phase `3` | `ibkr/` (`BrokerGateway`, `IbAsyncGateway`, `FakeIBGateway`) + `reconcile/` + `toldyou-broker doctor` |
| **6** | `ToldYou-Broker` | Phase `4` | `planner/` + `execution/` (`OPG` collared buys, `MOO` + `OCA` exits, native `GTC STP` sync) + `cycle --dry-run` |
| **7** | `ToldYou-Broker` | Phase `5` | `daemon/` (`XNYS` scheduler on macOS) + `toldyou-broker halt` / `resume` |
| **8** | Both repos | Phase `6` | 20-session macOS IB Paper soak + `toldyou-broker parity` (`<= 8 bps` open drift, `<= 0.50%` tracking error) |
| **9** | `ToldYou-Brain` | Phase `5.6` & `7` | Paid survivorship-free `BarProvider` (`validated` grade) → unlocks `SAFE-05` for micro-live pilot |

---

## 2. Exact SQLite `WAL` schema (`src/toldyou_broker/storage/`)

Open `$TOLDYOU_BROKER_DIR/state.db` with:

```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous = FULL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
```

All Monetary/Decimal columns are stored as `TEXT` (base-10 strings, never SQLite `REAL`) inside
`STRICT` tables:

```sql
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
```

### JSONL Audit Record Schema (`$TOLDYOU_BROKER_DIR/audit/YYYY-MM-DD.jsonl`)

Every line is one UTF-8 JSON object:

```json
{
  "seq": 42,
  "ts_utc": "2026-12-01T21:25:03.118Z",
  "event": "ORDER_SUBMITTED",
  "run_id": "live-core70-wise-2026-12-01",
  "symbol": "AAPL",
  "intent_id": "live-core70-wise-2026-12-01-AAPL-001",
  "details": {"order_style": "OPG_LMT", "qty": 38, "limit_price": "233.31", "ib_order_id": 104}
}
```

---

## 3. `positions_meta` lifecycle rules (`src/toldyou_broker/reconcile/`)

 Interactive Brokers tells us `(symbol, actual_shares, avg_cost)`, **not** strategy lifecycle fields
(`initial_stop`, `stage`, `sessions_held`, `highest_close`). Maintain `positions_meta` strictly by
these rules:

1. **First boot on clean paper/live account (`0` positions at IB):** Initialize `account_state`
   with `equity_high_water_mark = NetLiquidation`, `prior_close_equity = NetLiquidation`,
   `breaker_active = 0`, `rerisk_step = 0`.
2. **New `BUY` fill confirmed at open (`09:30 ET`):**
   - Insert `positions_meta`: `quantity = filled_qty`, `entry_price = avg_fill_price`,
     `entry_session = fill_session`, `initial_stop = intent.protective_stop`,
     `current_stop = intent.protective_stop`, `stage = "entered"`, `sessions_held = 0`,
     `highest_close = avg_fill_price`.
   - Immediately submit `GTC STP` for `filled_qty` at `intent.protective_stop`.
3. **Post-close `DecisionResponse` applied (`16:25 ET`):**
   - Persist `account_state.equity_high_water_mark = resp.next_equity_high_water_mark`,
     `breaker_active = resp.breaker_active`, `rerisk_step = resp.rerisk_step`.
   - For each `StopSyncInstruction` in `resp.target_stops` where **no** `SELL` intent exists for
     that symbol today: update `current_stop = max(old_stop, sync.stop_price)`,
     `stage = sync.stage`, `sessions_held = sync.sessions_held`,
     `highest_close = sync.highest_close`, and ratchet the resting IB `GTC STP` `auxPrice` upward.
   - Where a partial `SELL` intent (`take_profit_1`, `take_profit_2`, `rebalance_trim`) **is**
     staged for tomorrow's open: wait until tomorrow's opening fill confirms `remaining_qty`, then
     apply `stage`, `current_stop`, and resize the IB `GTC STP` to `remaining_qty`.
4. **Full exit fill OR intraday `GTC STP` fill:** Delete the row from `positions_meta` and mark
   `protective_stops.status` terminal.
5. **Share-count mismatch (`ib_shares != positions_meta.quantity` with no pending/recent fill):**
   - **Never guess.** Raise `ReconciliationConflictError` (blocks new trades while leaving existing
     stops intact). Provide `toldyou-broker reconcile apply-split --symbol SYM --ratio N` to adjust
     `quantity *= N` and `entry_price, initial_stop, current_stop, highest_close /= N` after an
     overnight stock split.

---

## 4. Exact `ib_async` mapping & IB error handling (`src/toldyou_broker/ibkr/`)

### 4.1 Contract & Account Tags

- **US Equity Contract:** `Stock(symbol=to_ibkr_symbol(sym), exchange="SMART", primaryExchange="NYSE", currency="USD")` — always resolve via `await ib.qualifyContractsAsync(contract)` so IB populates exact `conId` and `primaryExchange` (`NYSE` vs `NASDAQ`).
- **Account Values (`ib.accountValues(account=cfg.ibkr.account_id)`):**
  - Read rows where `currency == "USD"`:
  - `cash` → tag `"TotalCashValue"` (if negative on a margin-enabled paper account, clamp fail-closed
    by rejecting all `BUY`s via `SAFE-11`!).
  - `net_liquidation` → tag `"NetLiquidation"` (used for daily loss check `SAFE-02`).
- **Client ID separation:**
  - Scheduled daemon / `cycle`: `cfg.ibkr.client_id` (default `17`).
  - Read-only `doctor` / `status` probe: `cfg.ibkr.client_id + 100` with `readonly=True` so running
    `doctor` in another terminal never kicks off the running daemon!

### 4.2 Exact IB `Order` Constructors

| Action | `ib_async.Order(...)` Fields |
| --- | --- |
| **Collared Opening `BUY`** (`opg_collared_limit`) | `Order(action="BUY", totalQuantity=qty, orderType="LMT", lmtPrice=float(collar_px), tif="OPG", outsideRth=False, transmit=True, orderRef=intent.intent_id)` |
| **Uncollared Opening `BUY`** (`moo`) | `Order(action="BUY", totalQuantity=qty, orderType="MKT", tif="OPG", outsideRth=False, transmit=True, orderRef=intent.intent_id)` |
| **Partial Opening `SELL`** (`TP-1` / `TP-2` / trim) | `Order(action="SELL", totalQuantity=qty, orderType="MKT", tif="OPG", outsideRth=False, transmit=True, orderRef=intent.intent_id)` |
| **Full Exit Opening `SELL`** (paired with resting stop) | First modify resting `GTC STP` to add `ocaGroup=f"oca-{sym}-{run_id}", ocaType=1`; then place `Order(action="SELL", totalQuantity=qty, orderType="MKT", tif="OPG", ocaGroup=f"oca-{sym}-{run_id}", ocaType=1, outsideRth=False, transmit=True, orderRef=intent.intent_id)` |
| **Server-Side Protective Stop** | `Order(action="SELL", totalQuantity=held_qty, orderType="STP", auxPrice=float(stop_px), tif="GTC", outsideRth=False, transmit=True, orderRef=f"gtc-stop:{sym}")` |

*(Note: `ocaType = 1` in IB TWS API means **"Cancel all remaining orders with block"**, which gives
exchange/server-level protection against simultaneous double execution.)*

### 4.3 IB Error Code Classification

| IB Code(s) | Meaning | Required Handler Behaviour |
| --- | --- | --- |
| `2104`, `2106`, `2158` | Market-data farm info notifications (not errors!) | Log at `DEBUG`; **never** treat as order/socket errors |
| `110` | Price does not conform to minimum tick variation | Bug in tick rounding — mark order `REJECTED`, alert immediately |
| `200` | No security definition found | Contract qualification failed (`BRK.B` vs `BRK B` or delisted) — fail closed |
| `201` | Order rejected by IB risk/margin | Mark `REJECTED` in `orders`, log audit alert, do not retry blindly |
| `202` | Order cancelled | Expected on `OCA` peer cancel or expired `OPG`; verify expected reason |
| `1100` | Connectivity between IB and TWS/Gateway lost | Enter `DEGRADED_DISCONNECTED` state; pause submissions |
| `1101` | Connectivity restored — data lost | Re-subscribe `reqOpenOrders()` + `reqExecutions()` and run full `reconcile` |
| `1102` | Connectivity restored — data maintained | Verify `openOrders()` and resume normal schedule |

---

## 5. Definition of Done (DoD) for Every PR

1. `uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest --cov` pass
   with **≥ 90% branch coverage**.
2. Zero imports violating `tests/architecture/test_layers.py` and zero wall-clock calls violating
   `tests/architecture/test_determinism.py`.
3. Every new failure mode added to `safety/` or `execution/` has a deterministic test in `tests/`
   (using `FakeIBGateway` for Phases 3–6).
4. Relevant docs updated per [docs/README.md](README.md#which-document-do-i-update) and all Markdown
   links pass `tests/docs/test_docs_integrity.py`.
