# Architecture

This document defines the boundaries, layer DAG, state machines, and determinism rules of
`ToldYou-Broker`. `tests/architecture/` enforces the layer map and bans wall-clock calls inside
pure planning and safety modules.

## 1. Scope and strict non-goals

`ToldYou-Broker` answers one operational question per NYSE session:

> Given live holdings, cash, and resting orders at Interactive Brokers, plus a fresh
> `DecisionResponse` pulled from `ToldYou-Brain`, is every proposed action safe—and if so, which
> exact IBKR order submissions, cancellations, and GTC stop modifications execute it idempotently?

### Responsibilities vs. `ToldYou-Brain`

| Concern | `ToldYou-Brain` | `ToldYou-Broker` (this repo) |
| --- | --- | --- |
| Historical OHLCV, corporate actions, SEC fundamentals | Owns | Never touches |
| Indicators, signals, regime filter, portfolio weights | Owns | Never computes |
| Live IB Gateway socket, reconnects, contract qualification | Never touches | Owns |
| Source of truth for actual shares, cash, and open orders | Consumes snapshot | Owns (reconciled from IB) |
| Independent pre-trade safety checks & kill switch | Portfolio-level rules | Hard order/account limits (`SAFE-01..12`) |
| Resting server-side GTC protective stops at IB | Computes target stop price | Places, ratchets, resizes, and verifies at IB |
| Transactional order journal & `orderRef` deduplication | Stateless per `run_id` | SQLite `WAL` (`state.db`) + JSONL audit |

### Non-goals
- Computing indicators, overrides, or discretionary trade ideas.
- Sub-second HFT, market making, margin borrowing, short selling, options, or futures.
- Exposing unauthenticated public network ports (`ToldYou-Broker` is an outbound client to both
  local `IB Gateway` and local/private `ToldYou-Brain`).

---

## 2. Functional core, imperative shell

Just as `ToldYou-Brain` isolates `engine.decide()` as a pure function, `ToldYou-Broker` separates
**pure safety & order planning** from **stateful socket/HTTP/SQLite I/O**:

```python
gate_result = evaluate_safety_gate(
    broker_state=reconciled_state,
    decision=brain_decision,
    config=broker_config,
    now_utc=now_utc,
)
plan = build_execution_plan(
    broker_state=reconciled_state,
    decision=brain_decision,
    gate=gate_result,
    config=broker_config,
)
```

- `evaluate_safety_gate()` (Layer 3) and `build_execution_plan()` (Layer 5) perform **zero I/O**,
  read **no wall clock** (receiving `now_utc` explicitly), and mutate **nothing**.
- Given identical inputs, they emit the exact same `ExecutionPlan` (`CancelOrder`, `ModifyStop`,
  `PlaceEntryOrExit`, `PlaceProtectiveStop`), making every edge case testable in milliseconds
  without IB Gateway running.

---

## 3. Nine-layer package DAG

Every package under `src/toldyou_broker/` belongs to a numbered layer and may import **only** from
strictly lower-numbered layers. Same-layer cross-imports are forbidden and fail
`tests/architecture/test_layers.py`.

| Layer | Package | Responsibility | Phase |
| --- | --- | --- | --- |
| 0 | `core` | `Decimal` money/tick rounding, canonical↔IBKR symbols (`BRK.B` ↔ `BRK B`), typed errors | P0 (Exists) |
| 1 | `config` | Execution TOML schema (`BrokerConfig`), Mode-Port-Account validator, SHA-256 fingerprint | P0 (Exists) |
| 1 | `contracts` | Shared wire models with `ToldYou-Brain` (`OrderIntent`, `StopSyncInstruction`, `AccountSnapshot`, `DecisionResponse`) | P0 (Exists) |
| 1 | `storage` | SQLite `WAL` repository (`runs`, `orders`, `fills`, `positions_meta`, `kill_switch`) + JSONL audit writer | P1 |
| 2 | `brain_client` | Typed `httpx` client for `GET /v1/health`, `POST /v1/decisions`, `GET /v1/decisions/{run_id}` | P2 |
| 2 | `ibkr` | `BrokerGateway` protocol, `IbAsyncGateway` (`ib_async`), and deterministic `FakeIBGateway` | P3 |
| 3 | `safety` | Pure 12-rule `RiskGate` (`SAFE-01..12`), price-collar math, kill-switch latch evaluation | P2 |
| 4 | `reconcile` | Reconciles IB positions/cash/open orders against `storage` into `ReconciledAccountState` | P3 |
| 5 | `planner` | Pure diff from `(ReconciledAccountState, DecisionResponse, RiskGateResult)` to `ExecutionPlan` | P4 |
| 6 | `execution` | Idempotent plan executor: journals before send, submits to `BrokerGateway`, syncs post-fill GTC stops | P4 |
| 7 | `parity` | Compares executed paper fills & equity curve against `ToldYou-Brain` backtest replay | P6 |
| 8 | `daemon` | NYSE calendar scheduler (`post-close`, `pre-open`, `post-open`), health probe, signal handling | P5 |
| 9 | `cli` | `toldyou-broker` CLI entry point | P0 (Exists) |

```mermaid
flowchart TD
    cli --> daemon & parity & execution & planner & reconcile & safety & ibkr & brain_client & storage & config & contracts & core
    daemon --> parity & execution
    parity --> execution & brain_client & storage
    execution --> planner & reconcile & ibkr & storage
    planner --> reconcile & safety
    reconcile --> ibkr & storage
    safety --> config & contracts & core
    ibkr & brain_client & storage --> config & contracts & core
    config & contracts --> core
```

---

## 4. Core state machines

### 4.1 Primary Order Lifecycle (`orders` table)

Every `OrderIntent` goes through a persisted state transition **before** network transmission so a
crash between socket write and ACK can always be resolved on reconnect via `openOrders()` /
`reqExecutions()` matching `orderRef == intent_id`:

```mermaid
stateDiagram-v2
    [*] --> JOURNALED: write intent_id to SQLite before socket send
    JOURNALED --> SUBMITTED: ib.placeOrder() sent (orderRef = intent_id)
    SUBMITTED --> ACCEPTED: IB status PreSubmitted / Submitted
    ACCEPTED --> PARTIALLY_FILLED: partial execution callback
    PARTIALLY_FILLED --> FILLED: remaining shares executed
    ACCEPTED --> FILLED: full opening-auction execution
    ACCEPTED --> CANCELLED: unfilled OPG expired / manual halt
    SUBMITTED --> REJECTED: IB error 201 / margin / contract reject
    JOURNALED --> RECOVERED_ON_BOOT: crash before ACK; matched via reqExecutions/openOrders
    RECOVERED_ON_BOOT --> ACCEPTED
    RECOVERED_ON_BOOT --> FILLED
```

### 4.2 Native GTC Protective Stop Lifecycle (`protective_stops` table)

Every open position in `ToldYou-Broker` is paired 1-to-1 with a server-side `STP` (`tif = "GTC"`,
`outsideRth = False`) resting at Interactive Brokers:

```mermaid
stateDiagram-v2
    [*] --> PENDING_ENTRY_FILL: BUY MOO/OPG-LMT staged
    PENDING_ENTRY_FILL --> ACTIVE_AT_IB: entry fill confirmed -> submit GTC STP for filled_qty @ initial_stop
    ACTIVE_AT_IB --> RATCHETED_UP: post-close target_stop > active_stop -> modify auxPrice upward
    RATCHETED_UP --> ACTIVE_AT_IB: IB confirms modified auxPrice
    ACTIVE_AT_IB --> RESIZED_DOWN: partial SELL fill (TP-1 / TP-2 / trim) -> modify totalQuantity to remaining shares
    RESIZED_DOWN --> ACTIVE_AT_IB: IB confirms reduced quantity
    ACTIVE_AT_IB --> CANCELLED_FOR_FULL_EXIT: full SELL exit filled -> cancel GTC STP
    ACTIVE_AT_IB --> TRIGGERED_INTRADAY: price hits stop intraday -> IB executes exit automatically
    TRIGGERED_INTRADAY --> [*]
    CANCELLED_FOR_FULL_EXIT --> [*]
```

> [!IMPORTANT]
> **Race-condition prevention on full/partial exits:** When staging a next-open `SELL` order for a
> held position, `execution` links or immediately resizes/cancels the resting GTC `STP` upon open
> fill confirmation (or wraps full-position exits in an IB **One-Cancels-All (`OCA`)** group with
> the resting GTC stop!) so an opening-bell fill and an opening-bell stop trigger can **never**
> double-sell the same shares into an accidental short position.

---

## 5. Determinism rules

1. **No wall clock in pure layers.** `core`, `config`, `contracts`, `safety`, `reconcile`,
   `planner`, and `parity` must never call `datetime.now()`, `date.today()`, or `time.time()`. Only
   `cli.py`, `daemon/`, `execution/`, `brain_client/`, `ibkr/`, and `storage/` may read system time
   and pass `now_utc: datetime` inward. Enforced by `tests/architecture/test_determinism.py`.
2. **`Decimal` everywhere.** All prices, cash balances, stop levels, collars, and slippage figures
   use `decimal.Decimal` quantized to Reg NMS ticks (`$0.01` at or above `$1.00`). Floating-point
   values returned by `ib_async` are converted at the `ibkr` boundary via `str` → `Decimal`
   before touching any domain model.
3. **No unseeded randomness.** `ruff` (`TID251`) bans stdlib `random` across the repository.
