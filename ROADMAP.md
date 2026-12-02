# Roadmap

`ToldYou-Broker` is built safety-first: wire contracts, crash-safe journaling, the independent
12-rule risk gate, and a deterministic `FakeIBGateway` simulator come **before** a single live
order is allowed near Interactive Brokers. Every phase has explicit exit criteria.

```mermaid
flowchart LR
    P0["P0<br/>Foundation & Contracts"] --> P1["P1<br/>SQLite WAL & Audit"]
    P1 --> P2["P2<br/>Brain Client & Safety Gate"]
    P2 --> P3["P3<br/>IB Gateway & Reconcile"]
    P3 --> P4["P4<br/>Planner & GTC Stop Engine"]
    P4 --> P5["P5<br/>macOS Daemon & Kill Switch"]
    P5 --> P6["P6<br/>20-Session Paper Parity"]
    P6 --> P7["P7<br/>Live Readiness & v0.1.0"]
```

Status legend: ⬜ not started · 🟨 in progress · ✅ done

> [!TIP]
> **Handing over or starting implementation?** Read
> [docs/implementation-spec.md](docs/implementation-spec.md) first for the exact cross-repo build
> order (`ToldYou-Brain` ↔ `ToldYou-Broker`), SQLite `STRICT` DDL, `positions_meta` transitions,
> `ib_async` order constructors, and IB error-code handlers.

---

## Phase 0 — Foundation, Wire Contracts, & Open-Source Scaffold ✅

Establish the safety architecture, wire schemas (`v0.2`), strict tooling, and CI gates before any
socket code exists.

- ✅ `README.md`, `ROADMAP.md`, Apache-2.0 `LICENSE`, `CONTRIBUTING.md`, `SECURITY.md`, `AGENTS.md`,
  `CHANGELOG.md`, PR template, GitHub Actions CI, `pre-commit`
- ✅ Foundation design docs: [architecture](docs/architecture.md), [contracts](docs/contracts.md),
  [safety](docs/safety.md), [testing](docs/testing.md), [operations](docs/operations.md)
- ✅ ADRs `0001–0007` (pull-only model, `ib_async`, SQLite WAL + JSONL, native GTC stops, opening
  auction parity, Mode-Port-Account triple lock, `Decimal` + Reg NMS ticks)
- ✅ `src/toldyou_broker/core`: `Decimal` money/tick rounding (`round_to_tick`), canonical↔IBKR
  symbol normalizer (`BRK.B` ↔ `BRK B`), typed exception hierarchy
- ✅ `src/toldyou_broker/config`: strict `BrokerConfig` TOML schema enforcing the Mode-Port-Account
  triple lock, SHA-256 config fingerprinting, and reference [`configs/paper-mac.toml`](configs/paper-mac.toml)
- ✅ `src/toldyou_broker/contracts`: full `v0.2` wire models (`OrderIntent`, `StopSyncInstruction`,
  `PositionRecord`, `AccountSnapshot`, `DecisionResponse`, `HealthResponse`)
- ✅ `toldyou-broker` CLI: `version`, `config validate`, `config show`, `config fingerprint`
- ✅ Architecture, determinism, Markdown link, unit, and Hypothesis property tests (`>= 90%` branch
  coverage)

**Exit criteria:** `uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest --cov`
all pass locally with `>= 90%` branch coverage and zero broken documentation links. *(Met.)*

---

## Phase 1 — Crash-Safe SQLite WAL State Store & JSONL Audit Trail ✅

Persist every order lifecycle transition and operator action atomically on local disk
(`$TOLDYOU_BROKER_DIR`, default `~/.toldyou-broker`). Design: [ADR-0003](docs/adr/0003-sqlite-wal-plus-jsonl-audit.md).

- ✅ `storage` (`Layer 1`): SQLite `WAL` + `STRICT` schema (`runs`, `orders`, `protective_stops`,
  `fills`, `positions_meta`, `account_state`, `schema_migrations`)
- ✅ Atomic pre-send reservation `reserve_order(order)` enforcing `UNIQUE(intent_id)` (`DuplicateIntentError`)
- ✅ Structured append-only daily JSONL audit log (`audit/YYYY-MM-DD.jsonl`) with monotonic sequence
  numbers and `fsync`
- ✅ CLI inspection commands: `toldyou-broker status`, `toldyou-broker audit tail`

**Exit criteria:** simulated process crashes mid-transaction never corrupt `state.db` or allow a
duplicate `intent_id` reservation; every state mutation emits a matching JSONL audit record. *(Met.)*

---

## Phase 2 — `ToldYou-Brain` HTTP Client & Pure 12-Rule Safety Gate ✅

Connect to `ToldYou-Brain` Phase 6 HTTP API (`127.0.0.1:8787`) and enforce independent pre-trade
checks (`SAFE-01..12`). Design: [contracts.md](docs/contracts.md), [safety.md](docs/safety.md).

- ✅ `brain_client` (`Layer 2`): `httpx` client with Bearer token auth, strict `v0.2` Pydantic
  validation, deterministic timeouts, and automatic idempotent `GET /v1/decisions/{run_id}` recovery
- ✅ Cross-repo golden JSON Schema & live `v0.2` payload contract suite against `ToldYou-Brain`
- ✅ `safety` (`Layer 3`): pure `evaluate_safety_gate()` implementing `SAFE-01..12` (kill switch,
  daily loss cap, profile lock, NYSE freshness/expiry, data-grade check, clean order book, turnover
  cap, mandatory stop, risk-at-stop cap, position weight cap, `28%` hard cash floor, no-short guard,
  and monotonic stop ratchet)
- ✅ Collared `OPG` limit price calculator (`reference_price * (1 + max_entry_gap_bps)`)

**Exit criteria:** Hypothesis property tests prove no valid or adversarial `DecisionResponse` can
bypass the `28%` cash floor, `0.90%` single-order risk cap, Mode-Port-Account triple lock, or
downward stop-ratchet prohibition. *(Met.)*

---

## Phase 3 — `BrokerGateway`, `FakeIBGateway`, & IB Reconciliation ⬜

Quarantine `ib_async` behind a clean protocol and reconcile live broker holdings against local
metadata. Design: [ADR-0002](docs/adr/0002-ib-async-and-ib-gateway.md), [testing.md §3](docs/testing.md#3-tier-3--stateful-fakeibgateway-chaos--recovery-suite-testssimulation).

- ⬜ `ibkr` (`Layer 2`): `BrokerGateway` protocol, `IbAsyncGateway` (`127.0.0.1:4002`), handshake
  `managedAccounts()` triple-lock check, `Stock` contract qualification (`BRK.B` → `"BRK B"`), and
  reconnect handler
- ⬜ `FakeIBGateway`: deterministic in-memory broker simulator supporting opening auctions, collared
  limits, `OCA` groups, GTC `STP` triggers, partial fills, rejections, and socket disconnects
- ⬜ `reconcile` (`Layer 4`): merges IB positions/cash/open orders with `positions_meta` into
  `ReconciledAccountState` and flags orphan positions, missing GTC stops, or crash-interrupted
  `JOURNALED` orders
- ⬜ `toldyou-broker doctor` & `toldyou-broker sync` read-only pre-flight commands against macOS IB
  Gateway Paper

**Exit criteria:** `toldyou-broker doctor` connects to macOS IB Gateway Paper (`DU*`), qualifies all
38 universe contracts cleanly, and immediately aborts if pointed at a mismatched account or port.

---

## Phase 4 — Pure Execution Planner & Native GTC Stop Engine ⬜

Turn `(ReconciledAccountState, DecisionResponse, RiskGateResult)` into idempotent IB order actions
and maintain 100% server-side GTC stop coverage. Design: [ADR-0004](docs/adr/0004-native-gtc-protective-stops.md), [ADR-0005](docs/adr/0005-opening-auction-fill-parity.md).

- ⬜ `planner` (`Layer 5`): pure `build_execution_plan()` emitting ordered actions (`RatchetGtcStop`,
  `StageExitMooWithOca`, `StageEntryOpgLimit`)
- ⬜ `execution` (`Layer 6`): journals → submits with `orderRef` → tracks opening fills → places new
  GTC `STP` on entry fills → resizes GTC `STP` down on partial scale-outs (`TP-1` / `TP-2`) → runs
  `09:35 ET` 100% Stop-Coverage Audit
- ⬜ `toldyou-broker cycle --dry-run` and `toldyou-broker cycle`

**Exit criteria:** all 7 `FakeIBGateway` chaos scenarios in [testing.md §3](docs/testing.md#3-tier-3--stateful-fakeibgateway-chaos--recovery-suite-testssimulation)
pass—including crash-before-ACK recovery, partial scale-out stop resizing, and `OCA` zero-short
protection.

---

## Phase 5 — macOS Scheduled Daemon & Three-Tier Kill Switch ⬜

Run unattended across the NYSE daily cycle on macOS with instant operator intervention controls.
Design: [operations.md](docs/operations.md), [safety.md §4](docs/safety.md#4-three-tier-kill-switch).

- ⬜ `daemon` (`Layer 8`): `XNYS`-aware scheduler (`16:20 ET` post-close cycle, `09:25 ET` pre-open
  verification, `09:35 ET` stop-coverage audit, early-close `13:00 ET` support)
- ⬜ Three-tier kill switch CLI: `toldyou-broker halt`, `--cancel-entries`, `--flatten --confirm-flatten`,
  and `toldyou-broker resume --reason "..."`
- ⬜ Optional macOS `launchd` plist generator (`toldyou-broker service print-launchd`)

**Exit criteria:** unattended 5-session dry-run/paper soak survives nightly `23:45 ET` IB Gateway
auto-restarts and holiday/weekend skips without manual intervention.

---

## Phase 6 — 20-Session Paper-vs-Backtest Parity Gate ⬜

Prove empirically on your Mac's IB Paper (`DU*`) account that live execution matches
`ToldYou-Brain`'s simulated fills and risk rules before risking \$1 of real money.
Design: [testing.md §5](docs/testing.md#5-tier-5--20-session-paper-vs-backtest-parity-gate).

- ⬜ `parity` (`Layer 7`) + `toldyou-broker parity`: compares 20+ sessions of executed IB Paper fills,
  holdings, GTC stop ratchets, and daily equity against `ToldYou-Brain` backtest replay on the same
  frozen snapshot
- ⬜ Published parity report in `docs/parity/YYYY-MM-DD-paper-20d.md`

**Exit criteria:** **20 consecutive NYSE sessions** with **0** duplicate/orphan orders, **0**
un-stopped post-open holdings, **100%** position-set agreement (modulo documented gap-collar skips),
median open slippage **≤ 8 bps**, and cumulative tracking error **≤ 0.50%**.

---

## Phase 7 — Survivorship-Free Data, Micro-Live Pilot, & Open-Source `v0.1.0` ⬜

- ⬜ Upgrade `ToldYou-Brain` bar provider to a `validated`-grade survivorship-free vendor (satisfying
  `SAFE-05` for `mode = "live"`)
- ⬜ Micro-capital live pilot (`configs/live-mac.toml`, `U*` account, reduced initial capital)
- ⬜ Tagged open-source release `v0.1.0` paired with `ToldYou-Brain v0.1.0`
