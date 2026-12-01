# Documentation

Docs in `ToldYou-Broker` are first-class engineering specifications reviewed in lockstep with code.
`tests/docs/test_docs_integrity.py` verifies that every relative Markdown link resolves and every
execution profile in `configs/` validates cleanly.

## Map

| Document | Answers |
| --- | --- |
| [../ROADMAP.md](../ROADMAP.md) | Milestones from Phase 0 foundation through 20-session paper parity and live readiness |
| [architecture.md](architecture.md) | System boundaries, 9-layer import DAG, state machines, determinism rules |
| [contracts.md](contracts.md) | Wire protocol `v0.2` with `ToldYou-Brain`, idempotency keys, symbol mapping |
| [safety.md](safety.md) | Mode-Port-Account triple lock, `SAFE-01..12` pre-trade gates, GTC stop invariant, kill switch |
| [testing.md](testing.md) | Five-tier verification suite, `FakeIBGateway` fault injection, paper-vs-backtest parity |
| [operations.md](operations.md) | macOS IB Gateway setup, daily NYSE schedule (`America/New_York`), incident runbooks |
| [implementation-spec.md](implementation-spec.md) | Concrete handover spec: SQLite DDL, `positions_meta` rules, `ib_async` fields, IB error codes, build sequence |
| [adr/0001-executor-scope-and-pull-model.md](adr/0001-executor-scope-and-pull-model.md) | Why the broker pulls from the brain and owns zero signal logic |
| [adr/0002-ib-async-and-ib-gateway.md](adr/0002-ib-async-and-ib-gateway.md) | Why we use `ib_async` + local IB Gateway socket API |
| [adr/0003-sqlite-wal-plus-jsonl-audit.md](adr/0003-sqlite-wal-plus-jsonl-audit.md) | Why transactional order state uses SQLite WAL + append-only JSONL |
| [adr/0004-native-gtc-protective-stops.md](adr/0004-native-gtc-protective-stops.md) | Why protective stops rest natively at IB as GTC `STP` orders |
| [adr/0005-opening-auction-fill-parity.md](adr/0005-opening-auction-fill-parity.md) | Why entries/exits target the opening auction (`MOO` / collared `OPG` limit) |
| [adr/0006-mode-port-account-triple-lock.md](adr/0006-mode-port-account-triple-lock.md) | How we make accidental live-account routing structurally impossible |
| [adr/0007-decimal-and-tick-compliance.md](adr/0007-decimal-and-tick-compliance.md) | Why all prices, collars, and stops use `Decimal` and Reg NMS ticks |

## Which document do I update?

| You changed... | Update |
| --- | --- |
| Package layout or layer imports | [architecture.md](architecture.md) and `tests/architecture/test_layers.py` |
| Wire fields or HTTP endpoints with `ToldYou-Brain` | [contracts.md](contracts.md) (and `ToldYou-Brain/docs/decision-api.md` in lockstep) |
| Any pre-trade risk limit, collar, or kill-switch rule | [safety.md](safety.md), `configs/paper-mac.toml`, and `CHANGELOG.md` |
| Order types, stop sync, or IB Gateway behaviour | [operations.md](operations.md) and the relevant ADR in [adr/](adr/) |
| Test tiers, `FakeIBGateway`, or parity thresholds | [testing.md](testing.md) |
| User-facing CLI flags or config keys | [../README.md](../README.md) and [../CHANGELOG.md](../CHANGELOG.md) |

## ADR conventions

Copy [adr/0000-template.md](adr/0000-template.md), assign the next four-digit number, and never
rewrite an accepted ADR's decision—supersede it with a new ADR instead.
