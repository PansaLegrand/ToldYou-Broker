# Agent guidelines

Instructions for AI coding agents (and a quick brief for humans) working in `ToldYou-Broker`.

## Read first

- `docs/architecture.md`: 9-layer DAG, functional core (`safety` + `planner`), order & GTC stop state machines.
- `docs/contracts.md`: wire protocol `v0.2` shared with `ToldYou-Brain`.
- `docs/safety.md`: Mode-Port-Account triple lock, `SAFE-01..12` pre-trade gates, kill switch.
- `docs/implementation-spec.md`: exact SQLite DDL, `positions_meta` transitions, `ib_async` order constructors, IB error codes, and cross-repo build sequence.
- `docs/README.md`: which document must move with each kind of code change.

## Hard rules

1. **Layers.** `src/toldyou_broker/<pkg>` may import only from strictly lower layers listed in
   `docs/architecture.md`. Register any new package in `tests/architecture/test_layers.py` and in
   `docs/architecture.md`.
2. **Zero strategy/signal code.** Never add moving averages, P/E ranking, or alpha overrides here.
3. **`Decimal` for money, prices, collars, and ratios.** Parse TOML with `parse_float=Decimal`.
   Convert to `float` only at the final `ib_async` socket boundary after `round_to_tick()`.
4. **No wall clock** (`datetime.now`, `date.today`, `time.time`) inside pure layers (`core`,
   `config`, `contracts`, `safety`, `reconcile`, `planner`, `parity`). No stdlib `random`.
5. **Quarantine `ib_async` inside `ibkr/` (Layer 2).** Upper layers interact only through the
   typed `BrokerGateway` protocol so `FakeIBGateway` tests run offline in milliseconds.
6. **Never commit secrets, real IB account IDs (`U*` / real `DU*`), `.db` files, or `.jsonl` logs.**
7. **Do not weaken safety defaults, tests, or the 90% branch coverage gate** to turn a build green.

## Verify before finishing

```bash
uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest --cov
```
