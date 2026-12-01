"""Layer 1: strict execution profile schema, Mode-Port-Account triple lock, and fingerprinting."""

import hashlib
import json
import re
import tomllib
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from toldyou_broker.core import ConfigError, ExecutionMode, TripleLockError

_PAPER_PORTS = frozenset({4002, 7497})
_LIVE_PORTS = frozenset({4001, 7496})
_PAPER_PREFIXES = ("DU", "DF")
_LIVE_PREFIXES = ("U", "F")
_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")

Fraction = Annotated[Decimal, Field(gt=0, lt=1)]


class _Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BrokerMeta(_Section):
    name: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9-]*$")
    version: str = Field(pattern=_SEMVER_RE.pattern)
    mode: ExecutionMode
    description: str = Field(min_length=1)


class IbkrSection(_Section):
    host: str = Field(min_length=1)
    port: int = Field(ge=1, le=65535)
    client_id: int = Field(ge=1, le=9999)
    account_id: str = Field(min_length=3, pattern=r"^[A-Z]{1,2}[0-9]{5,12}$")
    connect_timeout_seconds: int = Field(ge=1, le=120)
    read_only: bool = False


class BrainSection(_Section):
    base_url: str = Field(min_length=8, pattern=r"^https?://")
    api_key_env: str = Field(min_length=1, pattern=r"^[A-Z][A-Z0-9_]*$")
    expected_profile: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9-]*$")
    expected_fingerprint: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    request_timeout_seconds: int = Field(ge=1, le=300)
    trigger_eod_ingest: bool = True


class ExecutionSection(_Section):
    entry_order_style: Literal["opg_collared_limit", "moo"] = "opg_collared_limit"
    exit_order_style: Literal["moo"] = "moo"
    max_entry_gap_bps: int = Field(ge=0, le=1000)
    stop_tif: Literal["GTC"] = "GTC"
    stop_outside_rth: Literal[False] = False
    use_oca_for_full_exits: bool = True


class SafetySection(_Section):
    min_cash_floor_pct: Fraction
    max_daily_loss_pct: Fraction = Field(le=Decimal("0.10"))
    max_risk_per_order_pct: Fraction = Field(le=Decimal("0.025"))
    max_position_pct: Fraction = Field(le=Decimal("0.25"))
    max_stop_distance_pct: Fraction = Field(le=Decimal("0.35"))
    max_session_turnover_pct: Decimal = Field(gt=0, le=Decimal("2.0"))


class ScheduleSection(_Section):
    timezone: Literal["America/New_York"] = "America/New_York"
    post_close_time: str = Field(pattern=_HHMM_RE.pattern)
    pre_open_check_time: str = Field(pattern=_HHMM_RE.pattern)
    stop_audit_time: str = Field(pattern=_HHMM_RE.pattern)


def verify_mode_port_account(mode: ExecutionMode, port: int, account_id: str) -> None:
    """Enforce the Mode-Port-Account Triple Lock (ADR-0006)."""
    if mode is ExecutionMode.PAPER:
        if port not in _PAPER_PORTS:
            raise TripleLockError(f"paper mode requires port in {sorted(_PAPER_PORTS)}, got {port}")
        if not account_id.startswith(_PAPER_PREFIXES):
            raise TripleLockError(f"paper mode requires DU*/DF* account_id, got {account_id!r}")
    else:
        if port not in _LIVE_PORTS:
            raise TripleLockError(f"live mode requires port in {sorted(_LIVE_PORTS)}, got {port}")
        if account_id.startswith(_PAPER_PREFIXES) or not account_id.startswith(_LIVE_PREFIXES):
            raise TripleLockError(f"live mode requires U*/F* live account_id, got {account_id!r}")


class BrokerConfig(_Section):
    """Top-level validated execution profile."""

    broker: BrokerMeta
    ibkr: IbkrSection
    brain: BrainSection
    execution: ExecutionSection
    safety: SafetySection
    schedule: ScheduleSection

    @model_validator(mode="after")
    def _enforce_triple_lock(self) -> Self:
        verify_mode_port_account(self.broker.mode, self.ibkr.port, self.ibkr.account_id)
        return self


def load_config(path: Path) -> BrokerConfig:
    """Load and strictly validate a TOML execution config using ``parse_float=Decimal``."""
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"{path}: cannot read file ({exc})") from exc

    try:
        parsed = tomllib.loads(raw_text, parse_float=Decimal)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: invalid TOML ({exc})") from exc

    try:
        return BrokerConfig.model_validate(parsed)
    except (ValidationError, TripleLockError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def fingerprint(config: BrokerConfig) -> str:
    """Return canonical ``sha256:<hex>`` digest of ``config``."""
    canonical = json.dumps(config.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


__all__ = [
    "BrainSection",
    "BrokerConfig",
    "BrokerMeta",
    "ExecutionSection",
    "IbkrSection",
    "SafetySection",
    "ScheduleSection",
    "fingerprint",
    "load_config",
    "verify_mode_port_account",
]
