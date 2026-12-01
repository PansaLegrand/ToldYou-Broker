# ADR-0002: Connect to local IB Gateway via `ib_async`

- **Status:** Accepted
- **Date:** 2026-12-01

## Context

Interactive Brokers offers three programmatic interfaces: the legacy callback-heavy official
`ibapi` Python package, the Java-backed Client Portal Web API gateway, and the modern asyncio
socket protocol implemented by `ib_async` (successor to `ib_insync`) speaking directly to
**IB Gateway** (`127.0.0.1:4002` paper / `4001` live).

## Decision

Use **`ib_async`** behind our internal `BrokerGateway` protocol (`src/toldyou_broker/ibkr/`),
connecting over localhost TCP to **IB Gateway** on macOS (and later Linux/Docker). All `ib_async`
types stay strictly quarantined inside `ibkr/`—upper layers see only immutable Pydantic/Decimal
models, allowing `FakeIBGateway` to substitute cleanly in tests.

## Consequences

- Clean `async`/`await` lifecycle for contract qualification, `openOrders`, `reqExecutions`, and
  disconnect events without multi-threaded `ibapi` boilerplate.
- Quarantining `ib_async` inside Layer 2 (`ibkr/`) keeps Layers 3–7 (`safety`, `reconcile`,
  `planner`, `execution`, `parity`) fast and deterministic in CI without IB Gateway installed.

## Alternatives considered

- **Official `ibapi` directly:** Requires manual reader/writer threads, request-ID correlation
  maps, and error-prone state assembly.
- **IB Client Portal REST API:** Requires managing a separate local Java HTTPS proxy with browser
  session keepalives and weaker `OCA` / GTC order ergonomics.
