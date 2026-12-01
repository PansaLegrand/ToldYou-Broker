# ToldYou-Broker

> A fail-closed, safety-first Interactive Brokers execution daemon for US equities, written in Python.

`ToldYou-Broker` is the execution counterpart to [`ToldYou-Brain`](https://github.com/PansaLegrand/ToldYou-Brain).
It **never** computes trading signals or chooses strategies. Instead, it connects to a local
Interactive Brokers Gateway (`ib_async`), reconciles live broker holdings and cash, pulls
post-close decisions from `ToldYou-Brain` over HTTP, enforces **twelve independent pre-trade
safety checks**, stages opening-auction orders, and maintains **native GTC protective stop orders
at Interactive Brokers** so every open position remains protected even if your Mac, network, or
brain service goes offline overnight.

> [!WARNING]
> **Pre-alpha.** Nothing here is ready for real money without completing the full paper-trading
> parity gate in [ROADMAP.md](ROADMAP.md#phase-6--20-session-paper-vs-backtest-parity-gate-).
> This software is for education and research, is not investment advice, and comes with no
> warranty. Automated order routing can lose money rapidly if misconfigured.

---

## Why a separate execution repository?

1. **Blast-radius & credential isolation:** `ToldYou-Brain` never touches Interactive Brokers
   credentials or open sockets. A research bug in a new strategy can at worst emit a bad
   recommendation—which `ToldYou-Broker`'s independent safety gate can reject before a single
   share reaches the market.
2. **Batch research vs. stateful broker lifecycle:** The brain is a stateless, deterministic batch
   function (`MarketView + AccountSnapshot -> DecisionResponse`). The broker is a stateful daemon
   managing socket reconnects, IB Gateway nightly restarts, partial fills, `orderRef` idempotency,
   and server-side GTC stop synchronization.
3. **Defence in depth:** Neither side trusts the other blindly. Even if the brain malfunctions,
   `ToldYou-Broker` enforces its own hard caps on single-order notional, daily turnover, cash
   floor, price collars, daily loss kill switch, and paper-vs-live account isolation.

---

## System topology (macOS-first, server-ready)

```mermaid
flowchart LR
    subgraph Mac["Your Mac (or private host)"]
        IBG["IB Gateway<br/>127.0.0.1:4002 (paper)<br/>127.0.0.1:4001 (live)"]
        subgraph Broker["ToldYou-Broker (this repo)"]
            SYNC["1. Reconcile IB state<br/>positions, cash, GTC stops"] --> CLIENT["2. Pull decision<br/>POST /v1/decisions"]
            CLIENT --> GATE["3. Independent Safety Gate<br/>12 hard pre-trade checks"]
            GATE --> PLAN["4. Execution Planner<br/>MOO/OPG-LMT + GTC STP ratchet"]
            PLAN --> STORE[("SQLite WAL state.db<br/>+ JSONL audit log")]
        end
        BRAIN["ToldYou-Brain API<br/>127.0.0.1:8787"]
    end
    IBG <-->|"ib_async socket"| SYNC
    PLAN -->|"idempotent orderRef"| IBG
    CLIENT <-->|"Bearer token + JSON"| BRAIN
```

---

## Five non-negotiable safety guarantees

| Guarantee | How `ToldYou-Broker` enforces it | Details |
| --- | --- | --- |
| **1. Overnight survival (server-side stops)** | Every held position must have a live, resting **GTC `STP` order at Interactive Brokers** matching `current_stop`. Stops ratchet **upward only** on longs and adjust share count automatically after partial scale-outs. | [safety.md §3](docs/safety.md#3-native-gtc-protective-stop-invariant), [ADR-0004](docs/adr/0004-native-gtc-protective-stops.md) |
| **2. Paper vs. Live Triple Lock** | `mode = "paper"` refuses to start unless `port ∈ {4002, 7497}` **and** the connected IB `account_id` starts with `"DU"`. `mode = "live"` additionally requires `data_quality_grade == "validated"` and `I_ACCEPT_LIVE_TRADING_RISK=true`. | [safety.md §1](docs/safety.md#1-mode-port-account-triple-lock), [ADR-0006](docs/adr/0006-mode-port-account-triple-lock.md) |
| **3. Fail-closed on any ambiguity** | Stale brain snapshot, expired `valid_until`, unexpected unknown ticker in the IB account, open un-reconciled orders, or socket desync ⇒ **zero new `BUY` orders**; existing GTC protective stops stay untouched at IB. | [safety.md §2](docs/safety.md#2-the-twelve-independent-pre-trade-checks) |
| **4. Exact idempotency across restarts** | Every IB order carries `orderRef = intent_id` (or `stop:<symbol>:<seq>`) and is journaled in SQLite `WAL` before transmission. Restarting the daemon or retrying a network call can never double-submit an order. | [contracts.md §4](docs/contracts.md#4-idempotency-and-crash-recovery), [ADR-0003](docs/adr/0003-sqlite-wal-plus-jsonl-audit.md) |
| **5. Backtest-to-live fill parity** | `ToldYou-Brain` simulates fills at next-session NYSE open + 5 bps slippage. `ToldYou-Broker` routes NYSE/NASDAQ opening-auction orders (`MOO` or collared `OPG` limit) and measures daily fill drift in bps against backtest replay. | [testing.md §5](docs/testing.md#5-tier-5--20-session-paper-vs-backtest-parity-gate), [ADR-0005](docs/adr/0005-opening-auction-fill-parity.md) |

---

## Layout

```
toldyou-broker/
├── src/toldyou_broker/
│   ├── core/          # Layer 0: Decimal money/tick helpers, canonical<->IBKR symbols, errors
│   ├── config/        # Layer 1: strict TOML execution profile schema, loader, SHA-256 fingerprint
│   ├── contracts/     # Layer 1: wire schemas shared with ToldYou-Brain (v0.2)
│   ├── storage/       # Layer 1: SQLite WAL state store + append-only JSONL audit trail (Phase 1)
│   ├── brain_client/  # Layer 2: typed HTTP client for ToldYou-Brain /v1/* endpoints (Phase 2)
│   ├── ibkr/          # Layer 2: BrokerGateway protocol, ib_async adapter, FakeIBGateway (Phase 3)
│   ├── safety/        # Layer 3: pure 12-rule RiskGate + Mode-Port-Account triple lock (Phase 2)
│   ├── reconcile/     # Layer 4: broker-vs-local position, cash, order, & GTC stop diffing (Phase 3)
│   ├── planner/       # Layer 5: pure intent + stop-ratchet -> BrokerAction plan builder (Phase 4)
│   ├── execution/     # Layer 6: idempotent submission, fill tracking, post-fill stop sync (Phase 4)
│   ├── parity/        # Layer 7: paper-vs-backtest fill & equity drift analyser (Phase 6)
│   ├── daemon/        # Layer 8: NYSE post-close/open scheduler, health check, kill switch (Phase 5)
│   └── cli.py         # Layer 9: `toldyou-broker` command-line entry point
├── configs/           # validated execution profiles (e.g. paper-mac.toml)
├── tests/             # unit, property, architecture, docs-integrity, FakeIB, and parity tests
└── docs/              # architecture, contracts, safety, testing, operations, ADRs 0001-0007
```

---

## CLI overview

```bash
uv sync

# Validate execution config and print its SHA-256 fingerprint (available in Phase 0):
uv run toldyou-broker config validate configs/paper-mac.toml
uv run toldyou-broker config show configs/paper-mac.toml

# Upcoming lifecycle commands (Phases 1–6; see ROADMAP.md):
# uv run toldyou-broker doctor   --config configs/paper-mac.toml   # check IB Gateway + Brain API
# uv run toldyou-broker sync     --config configs/paper-mac.toml   # reconcile IB positions & stops
# uv run toldyou-broker cycle    --config configs/paper-mac.toml --dry-run  # preview order plan
# uv run toldyou-broker cycle    --config configs/paper-mac.toml   # execute post-close cycle
# uv run toldyou-broker daemon   --config configs/paper-mac.toml   # scheduled macOS runner
# uv run toldyou-broker halt     --config configs/paper-mac.toml --cancel-entries  # kill switch
# uv run toldyou-broker parity   --config configs/paper-mac.toml --sessions 20     # drift report
```

---

## Documentation map

| Document | Covers |
| --- | --- |
| [ROADMAP.md](ROADMAP.md) | Phases 0–7, deliverables, and explicit promotion gates |
| [docs/architecture.md](docs/architecture.md) | 9-layer DAG, functional safety core, order & stop state machines |
| [docs/contracts.md](docs/contracts.md) | HTTP/JSON protocol v0.2 with `ToldYou-Brain`, symbol mapping, error handling |
| [docs/safety.md](docs/safety.md) | Triple lock, 12 pre-trade rules (`SAFE-01..12`), GTC stops, kill switch |
| [docs/testing.md](docs/testing.md) | 5-tier test pyramid, `FakeIBGateway` chaos matrix, 20-session parity gate |
| [docs/operations.md](docs/operations.md) | macOS IB Gateway setup, daily NYSE runbook, 2FA & disconnect recovery |
| [docs/implementation-spec.md](docs/implementation-spec.md) | Developer handover handbook: exact SQLite DDL, `ib_async` fields, error codes, build order |
| [docs/adr/](docs/adr/) | Architecture Decision Records (`ADR-0001` through `ADR-0007`) |

---

## Contributing & quality gates

See [CONTRIBUTING.md](CONTRIBUTING.md) and [AGENTS.md](AGENTS.md). Every commit must pass:

```bash
uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest --cov
```

## License

Apache-2.0. See [LICENSE](LICENSE).

## Disclaimer

This software is provided for educational and research purposes only. It does not constitute
financial, investment, or brokerage advice. Automated trading carries substantial risk of loss,
including broker outages, execution slippage, and software defects. Use strictly at your own risk.
