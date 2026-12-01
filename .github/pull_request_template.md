## Summary

<!-- What changed and why. Link issues or cross-repo ToldYou-Brain PRs. -->

## Type of change

- [ ] Code (no safety-limit or wire-contract change)
- [ ] Safety rule / risk limit change (`docs/safety.md` updated)
- [ ] Wire contract change (`docs/contracts.md` + `ToldYou-Brain` kept in lockstep)
- [ ] Docs only

## Checklist

- [ ] `uv run ruff check && uv run ruff format --check && uv run mypy && uv run pytest --cov` pass
- [ ] Docs updated per the table in [`docs/README.md`](../docs/README.md#which-document-do-i-update)
- [ ] Root `CHANGELOG.md` updated for user-facing or safety-relevant changes
- [ ] Zero real account numbers, API keys, or `.jsonl`/`.db` runtime files included
