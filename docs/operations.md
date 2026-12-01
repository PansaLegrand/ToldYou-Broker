# macOS Operations & Daily Runbook

`ToldYou-Broker` is designed to run cleanly on a personal Mac first (via `launchd` or a supervised
terminal session alongside **IB Gateway** and **`ToldYou-Brain`**), and later move unchanged to a
Linux VPS or container if desired.

---

## 1. Local macOS prerequisites

1. **Interactive Brokers Gateway (Standalone, not full TWS):**
   - Install IB Gateway on macOS and log into **Paper Trading** (`DU*` account).
   - Under *Configure → Settings → API → Settings*:
     - Enable *ActiveX and Socket Clients*.
     - Uncheck *Read-Only API* (only after `toldyou-broker doctor` passes!).
     - Socket port: **`4002`** (Paper).
     - Check *Allow connections from localhost only* (`127.0.0.1`).
   - Under *Configure → Settings → Lock and Exit*:
     - Set *Auto restart* (not *Auto logoff*) for `23:45 America/New_York` so IB Gateway survives
       Monday–Friday nights without re-typing credentials; complete weekly IBKR mobile 2FA on Sunday
       evening before Monday's session.
2. **Prevent macOS sleep during market & post-close windows:**
   - Run under `caffeinate -dimsu` (or configure macOS Power Adapter settings) so scheduled
     `16:20 ET` post-close and `09:25 ET` pre-open tasks never sleep mid-socket.
3. **Runtime directory (`$TOLDYOU_BROKER_DIR`, default `~/.toldyou-broker`):**
   ```
   ~/.toldyou-broker/
   ├── state.db                     # SQLite WAL transactional state
   ├── audit/YYYY-MM-DD.jsonl       # immutable append-only structured event log
   ├── parity/                      # paper-vs-backtest comparison reports
   └── KILL_SWITCH                  # optional sentinel file; presence halts new entries
   ```

---

## 2. Daily NYSE session timeline (`America/New_York`)

All scheduling uses the official `XNYS` calendar (`exchange_calendars`), automatically skipping US
market holidays and adjusting for `13:00 ET` early-close sessions (e.g. day after Thanksgiving,
Christmas Eve):

| Time (`ET`) | Stage | What happens |
| --- | --- | --- |
| `16:00` | **NYSE Close** | Regular trading session closes (`13:00` on early-close days). |
| `16:20` | **Brain EOD Refresh** | `ToldYou-Broker` calls `POST /v1/ingest` (or verifies `GET /v1/health` shows `last_session == today`). Consolidated closing prices are settled by `16:15–16:20 ET`. |
| `16:22` | **Broker Reconciliation** | Queries IB Gateway for settled/net cash, held shares, working orders, and resting GTC stops; builds `AccountSnapshot`. |
| `16:23` | **Decision & Safety Gate** | Calls `POST /v1/decisions`, validates `SAFE-01..12`, and builds deterministic `ExecutionPlan`. |
| `16:25` | **Stop Ratchet & Order Staging** | 1) Ratchets surviving GTC `STP` prices upward immediately (`target_stops`).<br/>2) Submits next-open `SELL` (`MOO`, linked via `OCA` to resting GTC stops on full exits) and `BUY` (`OPG` collared limit) orders to IB's pre-open queue. |
| `09:25` *(next session)* | **Pre-Open Health Check** | Verifies IB Gateway socket is connected after nightly reset and all staged `MOO`/`OPG` + `GTC STP` orders remain `PreSubmitted`/`Submitted`. |
| `09:30–09:32` | **Opening Auction & Stop Attachment** | Opening fills arrive: new `BUY` fills immediately trigger placement of their `GTC STP` at `protective_stop`; partial `SELL` fills resize the resting `GTC STP` share count; unfilled collared `BUY`s expire cleanly. |
| `09:35` | **100% Stop-Coverage Audit** | Verifies every held position at IB has an active `GTC STP` whose `totalQuantity == position_shares`. Any mismatch alerts immediately. |

---

## 3. Incident recovery runbooks

### Scenario A — Mac was asleep or offline at `16:25 ET`
- You wake the Mac at `22:00 ET` (or `08:30 ET` before the next open).
- Because `DecisionResponse.valid_until` extends through the next NYSE close—and opening-auction
  orders (`MOO` / `OPG`) are accepted by IB up until **`09:28:00 ET`** (NYSE/NASDAQ cutoff)—running
  `uv run toldyou-broker cycle --config configs/paper-mac.toml` anytime before `09:25 ET` executes
  the exact missed post-close cycle safely and idempotently!
- After `09:28 ET`, the daemon refuses to chase intraday prices (`fail-closed`), leaving existing
  GTC stops in place until that afternoon's `16:20 ET` cycle.

### Scenario B — Unrecognized position in the IB account
- Suppose you manually bought 10 shares of `TSLA` in TWS.
- Both `ToldYou-Brain` (`409 Conflict`) and `ToldYou-Broker` (`SAFE-06` / reconciliation check)
  refuse to emit new trades rather than guessing how to manage manual holdings. Close the manual
  position (or use a dedicated IB sub-account for `ToldYou-Broker`) to resume.

### Scenario C — Emergency stop / market disorder
- Run `uv run toldyou-broker halt --config configs/paper-mac.toml --cancel-entries` (or `touch ~/.toldyou-broker/KILL_SWITCH`).
- Working `BUY` orders cancel immediately; resting GTC protective stops remain active at IB.
