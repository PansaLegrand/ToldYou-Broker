# ADR-0004: Maintain native server-side GTC protective stops at Interactive Brokers

- **Status:** Accepted
- **Date:** 2026-12-01

## Context

A core user requirement is **overnight and outage protection**: if the user's Mac sleeps, loses
internet, or crashes during a market sell-off, open equity positions must not sit naked without a
stop loss. At the same time, `ToldYou-Brain`'s `cushion-runner` policy buffers intraday stops `6%`
below the daily close trail to avoid noise stop-hunts while still capping flash crashes.

## Decision

1. Every held position must be covered 1-for-1 in share quantity by a native **server-side `STP`
   order (`tif = "GTC"`, `outsideRth = False`)** resting at Interactive Brokers.
2. Each post-close cycle, `DecisionResponse.target_stops` ratchets surviving stops **monotonically
   upward** (`new_stop >= current_ib_stop`).
3. Full-position opening `SELL` orders share an IB **One-Cancels-All (`OCA`)** group with that
   symbol's resting GTC `STP`, and partial scale-outs immediately resize the GTC `STP` quantity down
   on fill confirmation—making accidental double-sells structurally impossible.

## Consequences

- Broker-hosted protection remains active 24/5 inside IB's matching infrastructure even if both
  `ToldYou-Brain` and `ToldYou-Broker` are completely powered off.
- Requires explicit post-open `100% Stop-Coverage Audit` (`09:35 ET`) to verify `stp_qty == held_qty`.

## Alternatives considered

- **Software-watched stops inside `ToldYou-Broker`:** Fails completely if the Mac or ISP goes down.
- **Outside-RTH stop triggers (`outsideRth = True`):** Illiquid pre-market/after-hours spreads can
  trigger false stop-outs on thin 100-share prints; standard RTH `STP` matches `ToldYou-Brain`'s
  gap-at-open backtest model.
