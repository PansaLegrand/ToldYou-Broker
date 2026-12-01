# Security policy

## Reporting a vulnerability

Please do **not** open a public GitHub issue for security or order-routing vulnerabilities. Use
GitHub's private vulnerability reporting ("Report a vulnerability" under the Security tab) once the
repository is public.

## Scope & operational rules

- **IBKR credentials stay inside IB Gateway.** `ToldYou-Broker` connects only to a local loopback
  socket (`127.0.0.1:4002` paper / `127.0.0.1:4001` live) and never stores IB usernames, passwords,
  or 2FA secrets.
- **`TOLDYOU_BRAIN_API_KEY` and real account IDs** belong in `.env` (git-ignored) or environment
  variables—never in `configs/*.toml`, tests, or documentation. Reference configs in `configs/` use
  synthetic placeholder IDs such as `DU0000000`.
- **Mode-Port-Account Triple Lock:** Never disable or bypass the check preventing `paper` configs
  from connecting to `4001`/`7496` or `U*`/`F*` live accounts.
