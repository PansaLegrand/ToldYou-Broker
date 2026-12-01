# ADR-0007: Use `Decimal` and Reg NMS tick rounding for all monetary and order math

- **Status:** Accepted
- **Date:** 2026-12-01

## Context

Interactive Brokers rejects equity limit or stop prices that carry sub-penny floating-point
artefacts (e.g. `212.80000000000004` triggers IB Error 110: *The price does not conform to the
minimum price variation for this contract*). Moreover, `ToldYou-Brain` serializes all prices and
ratios as exact base-10 strings (`ADR-0005` in `ToldYou-Brain`).

## Decision

1. Represent every price, cash balance, notional, collar, and risk ratio as `decimal.Decimal`.
2. Parse TOML floats with `tomllib.loads(..., parse_float=Decimal)`.
3. Round every outbound IB order price (`lmtPrice`, `auxPrice`) through `round_to_tick()` (`$0.01`
   for prices `>= $1.00`, `$0.0001` below `$1.00`), converting to `float` **only** at the final
   `ib_async.Order` boundary via `float(tick_rounded_decimal)`.

## Consequences

- Zero IB Error 110 tick-size rejections.
- Exact penny-for-penny agreement with `ToldYou-Brain` across JSON serialization boundaries.

## Alternatives considered

- **Binary `float` with `round(px, 2)`:** Still leaks IEEE-754 representation quirks into risk-cap
  comparisons and audit logs.
