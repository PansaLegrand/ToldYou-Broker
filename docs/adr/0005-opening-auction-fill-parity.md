# ADR-0005: Route opening-auction orders (`OPG` collared limit for buys, `MOO` for exits)

- **Status:** Accepted
- **Date:** 2026-12-01

## Context

`ToldYou-Brain` evaluates signals after the `16:00 ET` close and simulates fills at the **next
NYSE session's opening price** plus `5 bps` slippage. Submitting arbitrary intraday market orders at
`10:15 ET` or `15:45 ET` would introduce unmeasured execution drift relative to every validated
backtest. However, a pure uncollared `MOO` (`Market-On-Open`) `BUY` risks buying into an extreme
overnight gap-up (`+10%`), stretching initial stop distance well past the `0.6%` risk budget.

## Decision

1. **`BUY` entries** default to **Opening-Auction Collared Limit (`orderType = "LMT"`, `tif = "OPG"`)**
   priced at `round_to_tick(reference_price * (1 + max_entry_gap_bps), DOWN)` (default `+150 bps`).
   They participate in the official `09:30 ET` NYSE/NASDAQ opening cross at the single clearing
   price if within the collar, and expire automatically if the stock gapped away.
2. **`SELL` exits and trims** use **`MOO` (`orderType = "MKT"`, `tif = "OPG"`)** submitted before
   `09:28 ET` (falling back to marketable collared `LMT` only if routed manually during RTH),
   guaranteeing risk-reducing exits always execute at the opening print.

## Consequences

- Direct structural alignment with `ToldYou-Brain`'s next-open fill model, measurable to the basis
  point via `toldyou-broker parity`.
- Protects entries against adverse overnight gap-ups while guaranteeing exits never get left behind.

## Alternatives considered

- **Pure `MOO` on buys:** Simple, but a +12% overnight buyout/earnings gap doubles risk-at-stop.
- **VWAP / TWAP all day:** Good for \$50M+ institutional size, unnecessary complexity and backtest
  divergence for \$10k–\$1M liquid large-cap orders.
