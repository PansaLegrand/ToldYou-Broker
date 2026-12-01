# Safety Architecture & Independent Risk Gate

`ToldYou-Broker` treats `ToldYou-Brain` as an **untrusted advisor** when it comes to account
survival. Even if a bug in a new strategy profile emits an oversized, stale, or un-stopped order,
the pure `safety` layer (`Layer 3`) blocks it before it can reach Interactive Brokers.

---

## 1. Mode-Port-Account Triple Lock

Accidental live-account execution during paper testing is prevented by three simultaneous checks
enforced both at config load time (`Layer 1`) and immediately upon IB Gateway socket handshake
(`Layer 2/3`):

| Setting | `mode = "paper"` | `mode = "live"` |
| --- | --- | --- |
| Allowed IB Gateway / TWS port | `4002` (Gateway) or `7497` (TWS) **only** | `4001` (Gateway) or `7496` (TWS) **only** |
| Allowed IB `account_id` prefix | Must start with `"DU"` or `"DF"` | Must start with `"U"` or `"F"` (exact match required) |
| Minimum `data_quality_grade` | `"prototype"`, `"research"`, or `"validated"` | **`"validated"` only** (blocks Yahoo `prototype` snapshots!) |
| Environment confirmation | None | Requires `I_ACCEPT_LIVE_TRADING_RISK=true` |

If `ib.managedAccounts()` returns any account incompatible with `mode` or not matching
`ibkr.account_id`, `ToldYou-Broker` disconnects within milliseconds, latches an error in the audit
log, and places **zero** orders.

---

## 2. The twelve independent pre-trade checks (`SAFE-01` .. `SAFE-12`)

Every execution cycle evaluates `SAFE-01` through `SAFE-12` in deterministic order:

| ID | Scope | Rule | Failure Action |
| --- | --- | --- | --- |
| `SAFE-01` | Cycle | **Kill switch clear:** neither `state.db` kill-switch latch nor `~/.toldyou-broker/KILL_SWITCH` file is active | Block all `BUY` intents; allow protective stop ratchets |
| `SAFE-02` | Cycle | **Daily loss limit:** intraday + settled equity drop from prior NYSE close ≤ `safety.max_daily_loss_pct` (default `2.5%`) | Latch kill switch (`SAFE-01`); cancel pending `BUY` orders |
| `SAFE-03` | Cycle | **Profile lock:** `DecisionResponse.profile_name` (and optional pinned `profile_fingerprint`) matches `brain.expected_profile` | Reject entire `DecisionResponse` |
| `SAFE-04` | Cycle | **Freshness & expiry:** `session_as_of` equals latest completed NYSE session and `now_utc < valid_until` | Reject entire `DecisionResponse` |
| `SAFE-05` | Cycle | **Data quality gate:** `data_quality_grade >= minimum_grade_for_mode` (`validated` required in `live`) | Reject entire `DecisionResponse` |
| `SAFE-06` | Cycle | **Clean order book:** zero unexpected working non-stop orders at IB (`unexpected_open_orders == []`) | Fail closed; alert operator |
| `SAFE-07` | Cycle | **Single-session turnover cap:** gross `BUY + SELL` notional ≤ `safety.max_session_turnover_pct` of equity (default `85%`) | Reject entire `DecisionResponse` (catches runaway churn bugs) |
| `SAFE-08` | Per `BUY` | **Mandatory protective stop:** `protective_stop` is present, `< reference_price`, and distance ≤ `safety.max_stop_distance_pct` (default `18%`) | Reject individual `BUY` intent |
| `SAFE-09` | Per `BUY` | **Max risk-at-stop:** `quantity * (collar_price - protective_stop) / equity <= safety.max_risk_per_order_pct` (default `0.90%`) | Reject individual `BUY` intent |
| `SAFE-10` | Per `BUY` | **Max single-order & post-trade position notional:** order notional and resulting position ≤ `safety.max_position_pct` (default `12%`, or `15%` cap) | Reject individual `BUY` intent |
| `SAFE-11` | Per `BUY` | **Cash floor & zero-margin guard:** post-buy projected settled/net cash ≥ `safety.min_cash_floor_pct * equity` (default `28%` hard broker floor backing the brain's `30%` target; **never borrow on margin**) | Reject `BUY` intents once cash floor is reached |
| `SAFE-12` | Per `SELL` | **No accidental shorting:** `SELL` quantity ≤ currently reconciled settled+held shares at IB (`quantity <= held_shares`) | Clamp or reject excess `SELL`; never go net short |

---

## 3. Native GTC protective stop invariant

To satisfy *"never get liquidated overnight"*:

1. **100% stop coverage:** No long position may sit in the account after an opening fill without an
   active server-side `Order(action="SELL", orderType="STP", auxPrice=stop_price, tif="GTC")`
   confirmed (`Submitted` / `PreSubmitted`) by IB Gateway.
2. **Monotonic ratchet on surviving longs:** When `DecisionResponse.target_stops` updates a
   surviving position's stop, `planner` enforces `new_stop >= current_ib_stop`. If a buggy response
   ever attempts to **lower** a protective stop on an unchanged long position, `safety` rejects the
   downward move and keeps the tighter stop active at IB.
3. **Opening gap protection via collared `OPG` limit orders:** For `BUY` entries, rather than
   submitting an uncollared `MOO` that would buy blindly into a +15% overnight gap (widening risk
   far beyond `0.6%` of equity), default `entry_order_style = "opg_collared_limit"` submits an
   opening-auction `LMT` (`tif = "OPG"`) capped at `reference_price * (1 + max_entry_gap_bps)`
   (default `+150 bps` = `+1.5%`). If the stock gaps up +8% overnight, the opening order expires
   unfilled at `09:30:05 ET`—preserving capital cleanly. Marketable `SELL` exits (`STOP_THESIS`,
   `CIRCUIT_BREAKER`, `TRAIL_STOP`) use true `MOO` (`Market-On-Open`) so risk reductions **always**
   fill regardless of gap direction.

---

## 4. Three-tier kill switch

Operators can halt `ToldYou-Broker` in under one second via CLI (`toldyou-broker halt`) or by
touching `~/.toldyou-broker/KILL_SWITCH`:

| Mode | Command | Effect on Pending `BUY`s | Effect on Pending `SELL`s | Effect on Resting GTC Stops |
| --- | --- | --- | --- | --- |
| **Tier 1 — Soft Freeze** | `toldyou-broker halt` | Blocks future `BUY` cycles | Allows scheduled exits | **Kept live at IB** |
| **Tier 2 — Cancel Entries** | `toldyou-broker halt --cancel-entries` | Immediately cancels working `BUY` orders at IB | Allows scheduled exits | **Kept live at IB** |
| **Tier 3 — Emergency Flatten** | `toldyou-broker halt --flatten --confirm-flatten` | Cancels all working orders | Submits `MKT` (RTH) or `MOO` sell for 100% of shares | Cancelled via `OCA` as flatten fills |

Clearing a latched kill switch requires an explicit human action (`toldyou-broker resume --reason "..."`),
which writes a signed operator entry to the JSONL audit log.
