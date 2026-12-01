# ADR-0001: Pull-only execution daemon with zero signal logic

- **Status:** Accepted
- **Date:** 2026-12-01

## Context

`ToldYou-Brain` computes daily portfolio decisions from historical data, while `ToldYou-Broker`
routes orders to Interactive Brokers. We must decide which process initiates communication, which
side owns account truth, and whether the broker may adjust strategy logic intraday.

## Decision

`ToldYou-Broker` is a **pull-only execution daemon** containing **zero indicator or signal code**:

1. `ToldYou-Broker` reconciles live positions, cash, and open orders directly from IB Gateway (the
   single source of truth for holdings).
2. `ToldYou-Broker` sends `AccountSnapshot` to `ToldYou-Brain` (`POST /v1/decisions`) and receives
   `DecisionResponse` (`intents` + `target_stops`).
3. `ToldYou-Brain` never connects to `ToldYou-Broker` or holds broker credentials.

## Consequences

- `ToldYou-Brain` remains 100% stateless and offline-testable.
- Firewall posture is minimal: `ToldYou-Broker` opens outbound connections only.
- Strategy bugs cannot bypass `ToldYou-Broker`'s independent `safety` layer.

## Alternatives considered

- **Brain pushes webhooks to Broker:** Requires running an authenticated server inside the
  credential-holding broker process and splits position truth across two services.
- **Single monorepo process:** Couples research code churn directly to live socket stability.
