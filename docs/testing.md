# Testing & Verification Strategy

Execution bugs do not show up as lower Sharpe ratios—they show up as orphaned orders, duplicate
fills, missing stops, or accidental live routing. `ToldYou-Broker` uses a **five-tier test pyramid**
where the first three tiers run completely offline in CI on every commit (`>= 90%` branch coverage
required), Tier 4 runs against local macOS IB Gateway Paper, and Tier 5 gates live capital.

---

## 1. Tier 1 — Pure Unit, Property, & Architecture Tests (`tests/unit/`, `tests/architecture/`)

Runs in `< 3s` with zero sockets or files outside `tmp_path`:

- **Layer & determinism AST checks:** `test_layers.py` enforces the 9-layer DAG in
  [architecture.md §3](architecture.md#3-nine-layer-package-dag); `test_determinism.py` bans
  `datetime.now()`, `date.today()`, and `time.time()` in pure layers; `test_docs_integrity.py`
  resolves every Markdown link and validates `configs/*.toml`.
- **Hypothesis property tests:**
  - `to_ibkr_symbol` ↔ `from_ibkr_symbol` bijection (`BRK.B` ↔ `BRK B`) across arbitrary valid
    equity tickers.
  - Reg NMS tick rounding (`round_to_tick`): collars on `BUY` orders always round `DOWN` (never
    overpaying the cap); protective stops round `DOWN`; risk-at-stop never exceeds
    `safety.max_risk_per_order_pct`.
  - Monotonic stop ratchet: for any pair `(current_ib_stop, brain_target_stop)` on an unchanged long
    position, `effective_stop == max(current_ib_stop, brain_target_stop)`.
  - `SAFE-01..12` invariants: no combination of inputs can produce a `BUY` order when the cash floor
    (`28%`), daily loss limit (`2.5%`), or Mode-Port-Account triple lock is violated.

---

## 2. Tier 2 — Cross-Repo Golden Contract Tests (`tests/contracts/`)

Prevents drift between `ToldYou-Brain` and `ToldYou-Broker`:

- Golden JSON fixtures exported by `ToldYou-Brain` (`toldyou schema export` + sample
  `AccountSnapshot` and `DecisionResponse` payloads) are validated against `toldyou_broker.contracts`.
- Extra unknown fields (`extra = "forbid"`), float literals where `Decimal` strings are required,
  naive timestamps, or mismatched `schema_version` must fail fast with `ValidationError`.

---

## 3. Tier 3 — Stateful `FakeIBGateway` Chaos & Recovery Suite (`tests/simulation/`)

`FakeIBGateway` implements the exact `BrokerGateway` protocol in memory with programmable fills,
splits, rejections, and socket drops. Every Phase 3–5 PR must pass these deterministic scenarios:

| Scenario | Fault Injected | Expected Broker Behaviour |
| --- | --- | --- |
| **Crash after journal, before ACK** | Exception raised mid-`placeOrder`, followed by daemon restart | On boot, `reconcile` inspects `openOrders()` / `reqExecutions()` by `orderRef == intent_id`: zero duplicate submissions |
| **Opening gap above collar** | Stock opens `+6%` above `reference_price` (`collar = +1.5%`) | `OPG` limit order expires unfilled; pending GTC stop is never activated; cash stays safe |
| **Partial fill on `TP-1` scale-out** | `SELL 20` fills only `12` shares at open | Resting GTC `STP` resizes from `100` → `88` shares and ratchets `auxPrice` to breakeven |
| **Full exit + resting GTC stop race** | `SELL 80 MOO` staged while `80`-share GTC `STP` rests at IB | Linked `OCA` group cancels the GTC `STP` atomically on open fill; account never goes `-80` short |
| **Intraday stop-out** | `FakeIBGateway` triggers GTC `STP` at `11:15 ET` | Fill callback updates `state.db`, records realized loss in JSONL audit, and next post-close `AccountSnapshot` omits the closed position cleanly |
| **Nightly IB Gateway disconnect** | Socket drops at `23:45 ET` (IB nightly reset) | Exponential-backoff reconnect restores session and re-verifies all resting GTC stops |
| **Wrong account prefix (`U1234567` in `paper` mode)** | `FakeIBGateway` reports live `U*` account on port `4002` | Immediate disconnect within handshake; `TripleLockError` raised; zero orders sent |

---

## 4. Tier 4 — Local macOS IB Gateway Paper Smoke Test (`toldyou-broker doctor`)

Manual/scheduled pre-flight against real IB Gateway logged into your `DU*` paper account on
`127.0.0.1:4002`:

1. Connect read-only (`clientId = 99`), verify `DU*` account match and `NetLiquidation` /
   `TotalCashValue` parsing.
2. Qualify all symbols in the active profile (`AAPL`, `BRK B`, `NVDA`, ...) via
   `qualifyContractsAsync` and confirm `conId` resolution.
3. Call `ToldYou-Brain` `GET /v1/health` and run `toldyou-broker cycle --dry-run`, printing the
   exact `ExecutionPlan` table without transmitting orders.

---

## 5. Tier 5 — 20-Session Paper-vs-Backtest Parity Gate

Before **any** real capital is permitted (`Phase 6` → `Phase 7` promotion):

1. Run `ToldYou-Broker` unattended on macOS against IB Paper (`DU*`) for **at least 20 consecutive
   NYSE trading sessions** (~1 calendar month).
2. At the end of each week (and after session 20), run `toldyou-broker parity`, which replays
   `ToldYou-Brain`'s backtester on the exact frozen EOD snapshot covering those 20 sessions and
   compares paper execution vs. backtest simulation:

| Parity Metric | Pass Threshold |
| --- | --- |
| Unintended / duplicate / orphaned orders | **0** |
| Missing GTC protective stop incidents | **0** |
| Position-set agreement (`paper_symbols == backtest_symbols` after open) | **100%** (excluding documented collared gap-skips) |
| Median absolute opening fill slippage vs. backtest raw open | **≤ 8 bps** |
| Cumulative 20-session equity tracking error vs. backtest | **≤ 0.50%** |
