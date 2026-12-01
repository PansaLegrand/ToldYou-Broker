# Changelog

All notable changes to `ToldYou-Broker` are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Phase 0 foundation documentation: `README.md`, `ROADMAP.md`, `docs/architecture.md`,
  `docs/contracts.md`, `docs/safety.md`, `docs/testing.md`, `docs/operations.md`, and ADRs `0001–0007`.
- Open-source scaffold: Apache-2.0 `LICENSE`, `CONTRIBUTING.md`, `SECURITY.md`, `AGENTS.md`, PR
  template, `pre-commit`, and GitHub Actions CI.
- `core` package (Layer 0): `Decimal` money & Reg NMS tick rounding (`round_to_tick`), bijective
  canonical↔IBKR symbol translation (`BRK.B` ↔ `BRK B`), and typed error hierarchy.
- `config` package (Layer 1): strict `BrokerConfig` TOML schema enforcing the Mode-Port-Account
  triple lock, SHA-256 config fingerprinting, and reference [`configs/paper-mac.toml`](configs/paper-mac.toml).
- `contracts` package (Layer 1): Contract Schema `v0.2` models (`OrderIntent`,
  `StopSyncInstruction`, `PositionRecord`, `AccountSnapshot`, `DecisionResponse`, `HealthResponse`).
- `toldyou-broker` CLI (Layer 9): `version`, `config validate`, `config show`, `config fingerprint`.
- Architecture, determinism, documentation-link, unit, and Hypothesis property test suites.
