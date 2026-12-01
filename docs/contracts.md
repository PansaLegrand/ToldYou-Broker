# Wire Contracts (`ToldYou-Brain` ↔ `ToldYou-Broker`)

This document specifies **Contract Schema `v0.2`**, the language-neutral HTTP + JSON boundary
between `ToldYou-Brain` (server on `127.0.0.1:8787`) and `ToldYou-Broker` (client). Both
repositories validate payloads strictly (`extra = "forbid"`, `Decimal` strings on the wire,
timezone-aware ISO-8601 UTC timestamps).

---

## 1. Communication direction & authentication

- **Direction:** Pull-only. `ToldYou-Broker` initiates all HTTP calls to `ToldYou-Brain`.
  `ToldYou-Brain` never calls `ToldYou-Broker` and holds zero knowledge of Interactive Brokers.
- **Authentication:** Every request carries `Authorization: Bearer <TOLDYOU_BRAIN_API_KEY>`.
  Requests missing or failing constant-time token comparison return `401 Unauthorized`.
- **Transport:** Loopback `http://127.0.0.1:8787` on a single Mac, or mutually authenticated
  private network / WireGuard / TLS when split across hosts.

---

## 2. Endpoints

| Method & Path | Purpose | Idempotent? | Success | Failure Codes |
| --- | --- | --- | --- | --- |
| `GET /v1/health` | Verify loaded strategy profile, fingerprint, latest snapshot ID, data grade, and NYSE session freshness | Yes | `200 OK` | `401`, `503` |
| `POST /v1/ingest` | *(Optional trigger)* Refresh EOD market data, run quality gate, freeze new snapshot | Yes (content-addressed) | `200 OK` | `401`, `422`, `502` |
| `POST /v1/decisions` | Submit reconciled `AccountSnapshot`; run `engine.decide()`; persist audit; return `DecisionResponse` | Yes (keyed by `(session, profile_fp, snapshot_sha)`) | `200 OK` | `401`, `409`, `422`, `503` |
| `GET /v1/decisions/{run_id}` | Fetch previously persisted `DecisionResponse` on network timeout / daemon restart | Yes | `200 OK` | `401`, `404` |

### HTTP failure semantics (`ToldYou-Broker` reaction)

| Status | Meaning from `ToldYou-Brain` | `ToldYou-Broker` action |
| --- | --- | --- |
| `401` | Invalid or missing Bearer token | Abort cycle immediately; alert operator; touch no orders |
| `409` | Reconciliation conflict (`open_order_symbols` non-empty, unknown held symbol outside profile universe, or `account.as_of > snapshot.last_session`) | Fail closed: emit **zero** new orders; keep existing GTC stops active at IB |
| `422` | Schema validation error or stale market snapshot (`snapshot.last_session < expected_completed_nyse_session`) | Fail closed: refuse stale decisions; retry ingest once if configured, else halt |
| `5xx` / timeout | Brain unavailable or crashed mid-response | Retry `GET /v1/decisions/{run_id}` with exponential backoff (3 attempts); if unresolvable, fail closed |

---

## 3. Schemas (`schema_version = "0.2"`)

All numbers representing money, prices, weights, or ratios are serialized as **base-10 strings**
(e.g. `"212.80"`, `"0.0060"`), never JSON floats.

### 3.1 `AccountSnapshot` (sent by `ToldYou-Broker` in `POST /v1/decisions`)

Constructed by merging live IBKR holdings & settled/net cash (`ib.positions()`,
`ib.accountValues()`) with position lifecycle metadata persisted in `ToldYou-Broker`'s `state.db`
(`entry_session`, `initial_stop`, `stage`, `sessions_held`, `highest_close`):

```json
{
  "schema_version": "0.2",
  "as_of": "2026-12-01",
  "cash": "41250.35",
  "equity_high_water_mark": "104820.00",
  "breaker_active": false,
  "rerisk_step": 0,
  "open_order_symbols": [],
  "positions": [
    {
      "symbol": "NVDA",
      "sector": "technology",
      "quantity": 65,
      "entry_price": "132.40",
      "entry_session": "2026-10-14",
      "initial_stop": "119.20",
      "current_stop": "135.00",
      "stage": "scaled_out",
      "sessions_held": 34,
      "highest_close": "148.90"
    }
  ]
}
```

> [!NOTE]
> `open_order_symbols` lists only **pending entry/exit equity orders** (`MKT`, `MOO`, `LMT`),
> **excluding** resting server-side GTC protective `STP` orders managed by `ToldYou-Broker` (since
> every held position intentionally carries a resting GTC `STP` at IB!). Any unexpected working
> entry/exit order causes `open_order_symbols` to be non-empty so both sides fail closed (`409`).

### 3.2 `DecisionResponse` (returned by `ToldYou-Brain`)

`v0.2` extends `v0.1`'s `OrderIntent[]` with explicit **account-level state transitions**
(`next_equity_high_water_mark`, `breaker_active`, `rerisk_step`) and **`target_stops`**
(`StopSyncInstruction[]`), so `ToldYou-Broker` can ratchet resting GTC stops upward on quiet days
when `intents` is empty:

```json
{
  "schema_version": "0.2",
  "run_id": "live-core70-wise-2026-12-01",
  "session_as_of": "2026-12-01",
  "created_at": "2026-12-01T21:25:00Z",
  "valid_until": "2026-12-02T21:05:00Z",
  "profile_name": "core70-wise",
  "profile_version": "0.2.0",
  "profile_fingerprint": "sha256:ce0bd34ad39959adc1ae591666f02ace78b02eb7f3acaf337a7afdd61d55cb0a",
  "snapshot_id": "snap-30d5e1f9bd1b01bf",
  "data_quality_grade": "prototype",
  "regime_bullish": true,
  "equity": "105435.85",
  "cash": "41250.35",
  "next_equity_high_water_mark": "105435.85",
  "breaker_active": false,
  "rerisk_step": 0,
  "exposure_cap": "0.70",
  "intents": [
    {
      "schema_version": "0.2",
      "intent_id": "live-core70-wise-2026-12-01-AAPL-001",
      "run_id": "live-core70-wise-2026-12-01",
      "session": "2026-12-01",
      "created_at": "2026-12-01T21:25:00Z",
      "valid_until": "2026-12-02T21:05:00Z",
      "symbol": "AAPL",
      "side": "BUY",
      "quantity": 38,
      "order_type": "MARKET",
      "limit_price": null,
      "reference_price": "229.87",
      "protective_stop": "212.80",
      "reason": "entry",
      "rationale": "uptrend close 229.87 > SMA20 225.10 > SMA50 221.40, mom=11.20%",
      "risk_at_stop_pct_equity": "0.0060",
      "strategy": "core70-wise/trend-momentum"
    }
  ],
  "target_stops": [
    {
      "symbol": "NVDA",
      "sector": "technology",
      "target_quantity": 65,
      "stop_price": "138.40",
      "stage": "runner",
      "sessions_held": 35,
      "highest_close": "151.20",
      "reason": "ratchet_stop"
    }
  ],
  "notes": [
    "normal regime: cap=70%",
    "AAPL: BUY 38 @ ~229.87 (stop 212.80, risk 0.60%)"
  ]
}
```

Why `reference_price` on `OrderIntent`?
- `OrderIntent.reference_price` carries `session_as_of`'s closing price (`229.87`).
- When `ToldYou-Broker` stages an opening-auction collared limit order (`OPG` `LMT`) instead of a
  blind `MOO` order, it computes `collar_limit = round_to_tick(reference_price * (1 + max_gap_bps))`
  directly from `reference_price`—preventing buying into a +12% overnight M&A gap-up that would
  violate the planned stop distance!

---

## 4. Idempotency and crash recovery

1. **Deterministic `intent_id`:** `ToldYou-Brain` assigns `{run_id}-{symbol}-{seq:03d}`.
2. **Pre-send SQLite journal:** Before calling `ib.placeOrder()`, `ToldYou-Broker` inserts a row in
   `orders(intent_id PRIMARY KEY, run_id, status='JOURNALED', ...)`. A duplicate `intent_id` hits a
   `UNIQUE` constraint and is skipped cleanly.
3. **IB `orderRef` tagging:** Every IB `Order` sets `order.orderRef = intent.intent_id` (and GTC
   stops set `order.orderRef = f"gtc-stop:{symbol}:{run_id}"`). On daemon restart, `reconcile`
   queries `ib.openOrders()` and `ib.reqExecutions()`, matching `orderRef` back to `JOURNALED` rows
   so zero orders are ever orphaned or sent twice.

---

## 5. Canonical ↔ IBKR symbol normalization

`ToldYou-Brain` uses dot-separated share classes (`BRK.B`, `BF.B`), whereas Interactive Brokers US
equity contracts (`ib_async.Stock`) use space-separated symbols (`"BRK B"`, `"BF B"`) with
`exchange = "SMART"`, `primaryExchange = "NYSE"` (or `"NASDAQ"` as qualified), `currency = "USD"`.

| Canonical (`ToldYou-Brain` / Wire JSON) | IBKR `Stock.symbol` | Round-trip rule |
| --- | --- | --- |
| `AAPL` | `"AAPL"` | Identity |
| `BRK.B` | `"BRK B"` | `to_ibkr_symbol`: replace `"."` with `" "` |
| `BF.B` | `"BF B"` | `from_ibkr_symbol`: replace `" "` with `"."` |

Both helpers live in `toldyou_broker.core.symbols` and are property-tested for exact bijection
(`from_ibkr_symbol(to_ibkr_symbol(s)) == s`) across all valid canonical tickers.
