# Contributing

Thanks for helping keep `ToldYou-Broker` safe and reliable. Read [docs/README.md](docs/README.md),
[docs/architecture.md](docs/architecture.md), and [docs/safety.md](docs/safety.md) before opening a
pull request.

## Setup

```bash
uv sync                      # creates .venv with Python 3.12 and locked dev tools
uv run pre-commit install    # optional: run lint, mypy, and pytest on every commit
```

## Everyday commands

| Task | Command |
| --- | --- |
| Run tests | `uv run pytest` |
| Tests with branch coverage (`>= 90%`) | `uv run pytest --cov` |
| Lint / auto-fix | `uv run ruff check --fix` |
| Format | `uv run ruff format` |
| Strict type-check | `uv run mypy` |
| Validate execution configs | `uv run toldyou-broker config validate configs/*.toml` |
| Config SHA-256 fingerprint | `uv run toldyou-broker config fingerprint configs/paper-mac.toml` |

## Non-negotiables

1. **Zero signal logic in this repository.** Strategy rules belong in `ToldYou-Brain`.
2. **Never weaken `SAFE-01..12` or the Mode-Port-Account triple lock** without an ADR and explicit
   owner sign-off.
3. **`Decimal` for all prices, cash, collars, and ratios.** Never binary `float` inside domain models.
4. **Respect the 9-layer DAG** (`tests/architecture/test_layers.py`) and **no wall clock in pure
   layers** (`tests/architecture/test_determinism.py`).
5. **Never commit real IB account numbers, API tokens, SQLite databases, or JSONL audit logs.**

## Commits and PRs

- [Conventional Commits](https://www.conventionalcommits.org/): `feat:`, `fix:`, `docs:`,
  `refactor:`, `test:`, `chore:`.
- Significant architectural or safety choices require an ADR in `docs/adr/`.
