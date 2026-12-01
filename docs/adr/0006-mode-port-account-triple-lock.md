# ADR-0006: Enforce a Mode-Port-Account Triple Lock between paper and live trading

- **Status:** Accepted
- **Date:** 2026-12-01

## Context

On a single workstation running IB Gateway, switching from Paper (`4002`, `DU*` account) to Live
(`4001`, `U*` account) is a one-line port change if unguarded. Routing experimental `prototype`-grade
decisions to a live brokerage account by mistake is an unacceptable operational hazard.

## Decision

Enforce a three-key lock across `config` (Layer 1) and `safety` (Layer 3):

1. `mode = "paper"` requires `ibkr.port in {4002, 7497}` **and** `ibkr.account_id` starting with
   `"DU"` or `"DF"`, verified against `ib.managedAccounts()` before any non-read call.
2. `mode = "live"` requires `ibkr.port in {4001, 7496}`, `ibkr.account_id` starting with `"U"` or
   `"F"`, `DecisionResponse.data_quality_grade == "validated"`, **and** environment variable
   `I_ACCEPT_LIVE_TRADING_RISK=true`.

## Consequences

- Misconfigured TOML files fail validation before opening a socket.
- Even if IB Gateway itself is logged into a live account on a non-standard port, the post-handshake
  `managedAccounts()` check aborts immediately.

## Alternatives considered

- **Single `port` field without `mode`:** Too easy to edit `4002 -> 4001` during debugging.
