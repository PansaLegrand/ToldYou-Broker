"""Layer 1: Contract Schema v0.2 wire models shared between ToldYou-Brain and ToldYou-Broker."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from toldyou_broker.core import QualityGrade, Side, Symbol, parse_symbol, to_decimal

CONTRACT_SCHEMA_VERSION: Literal["0.2"] = "0.2"


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class IntentReason(StrEnum):
    ENTRY = "entry"
    INITIAL_STOP = "initial_stop"
    BREAKEVEN_STOP = "breakeven_stop"
    TRAIL_STOP = "trail_stop"
    TIME_STOP = "time_stop"
    THESIS_STOP = "thesis_stop"
    TAKE_PROFIT_1 = "take_profit_1"
    TAKE_PROFIT_2 = "take_profit_2"
    CIRCUIT_BREAKER = "circuit_breaker"
    REBALANCE_TRIM = "rebalance_trim"


class PositionStage(StrEnum):
    ENTERED = "entered"
    SCALED_OUT = "scaled_out"
    RUNNER = "runner"


def _strict_dec(value: object) -> Decimal:
    if isinstance(value, Decimal | int | str):
        return to_decimal(value)
    raise ValueError(f"expected Decimal or base-10 string, got {type(value).__name__}")


def _opt_strict_dec(value: object) -> Decimal | None:
    if value is None:
        return None
    return _strict_dec(value)


class OrderIntent(BaseModel):
    """Single auditable, idempotent, expiring equity order instruction from ToldYou-Brain."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["0.1", "0.2"] = CONTRACT_SCHEMA_VERSION
    intent_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    session: date
    created_at: datetime
    valid_until: datetime
    symbol: Symbol
    side: Side
    quantity: int = Field(gt=0)
    order_type: OrderType
    limit_price: Decimal | None = Field(default=None, gt=0)
    reference_price: Decimal | None = Field(default=None, gt=0)
    protective_stop: Decimal | None = Field(default=None, gt=0)
    reason: IntentReason
    rationale: str = Field(min_length=1)
    risk_at_stop_pct_equity: Decimal | None = Field(default=None, ge=0, lt=1)
    strategy: str = Field(min_length=1)

    @field_validator("symbol", mode="before")
    @classmethod
    def _norm_sym(cls, value: object) -> Symbol:
        if not isinstance(value, str):
            raise ValueError("symbol must be a string")
        return parse_symbol(value)

    @field_validator(
        "limit_price",
        "reference_price",
        "protective_stop",
        "risk_at_stop_pct_equity",
        mode="before",
    )
    @classmethod
    def _no_float(cls, value: object) -> Decimal | None:
        return _opt_strict_dec(value)

    @model_validator(mode="after")
    def _check_invariants(self) -> Self:
        if self.created_at.tzinfo is None or self.valid_until.tzinfo is None:
            raise ValueError("created_at and valid_until must be timezone-aware")
        if self.valid_until <= self.created_at:
            raise ValueError("valid_until must be after created_at")
        if self.order_type is OrderType.LIMIT and self.limit_price is None:
            raise ValueError("LIMIT intent requires limit_price")
        if self.order_type is OrderType.MARKET and self.limit_price is not None:
            raise ValueError("MARKET intent must not set limit_price")
        if (
            self.side is Side.BUY
            and self.protective_stop is not None
            and self.reference_price is not None
            and self.protective_stop >= self.reference_price
        ):
            raise ValueError("BUY protective_stop must be below reference_price")
        return self

    @field_serializer(
        "limit_price", "reference_price", "protective_stop", "risk_at_stop_pct_equity"
    )
    def _ser_opt_dec(self, value: Decimal | None) -> str | None:
        return None if value is None else format(value, "f")


class StopSyncInstruction(BaseModel):
    """Post-decision target GTC protective stop state for one surviving long position."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: Symbol
    sector: str = Field(min_length=1)
    target_quantity: int = Field(gt=0)
    stop_price: Decimal = Field(gt=0)
    stage: PositionStage
    sessions_held: int = Field(ge=0)
    highest_close: Decimal = Field(gt=0)
    reason: Literal["keep_stop", "ratchet_stop", "breakeven_stop", "new_entry_stop"] = (
        "ratchet_stop"
    )

    @field_validator("symbol", mode="before")
    @classmethod
    def _norm_sym(cls, value: object) -> Symbol:
        if not isinstance(value, str):
            raise ValueError("symbol must be a string")
        return parse_symbol(value)

    @field_validator("stop_price", "highest_close", mode="before")
    @classmethod
    def _no_float(cls, value: object) -> Decimal:
        return _strict_dec(value)

    @field_serializer("stop_price", "highest_close")
    def _ser_dec(self, value: Decimal) -> str:
        return format(value, "f")


class PositionRecord(BaseModel):
    """Tracked state of one open long position sent inside ``AccountSnapshot``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: Symbol
    sector: str = Field(min_length=1)
    quantity: int = Field(gt=0)
    entry_price: Decimal = Field(gt=0)
    entry_session: date
    initial_stop: Decimal = Field(gt=0)
    current_stop: Decimal = Field(gt=0)
    stage: PositionStage = PositionStage.ENTERED
    sessions_held: int = Field(ge=0)
    highest_close: Decimal = Field(gt=0)

    @field_validator("symbol", mode="before")
    @classmethod
    def _norm_sym(cls, value: object) -> Symbol:
        if not isinstance(value, str):
            raise ValueError("symbol must be a string")
        return parse_symbol(value)

    @field_validator("entry_price", "initial_stop", "current_stop", "highest_close", mode="before")
    @classmethod
    def _no_float(cls, value: object) -> Decimal:
        return _strict_dec(value)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.initial_stop >= self.entry_price:
            raise ValueError("initial_stop must be below entry_price for a long position")
        return self

    @field_serializer("entry_price", "initial_stop", "current_stop", "highest_close")
    def _ser_dec(self, value: Decimal) -> str:
        return format(value, "f")


class AccountSnapshot(BaseModel):
    """Point-in-time broker state sent to ToldYou-Brain ``POST /v1/decisions``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["0.1", "0.2"] = CONTRACT_SCHEMA_VERSION
    as_of: date
    cash: Decimal = Field(ge=0)
    equity_high_water_mark: Decimal = Field(gt=0)
    breaker_active: bool = False
    rerisk_step: int = Field(default=0, ge=0, le=10)
    open_order_symbols: tuple[Symbol, ...] = ()
    positions: tuple[PositionRecord, ...] = ()

    @field_validator("cash", "equity_high_water_mark", mode="before")
    @classmethod
    def _no_float(cls, value: object) -> Decimal:
        return _strict_dec(value)

    @field_validator("open_order_symbols", mode="before")
    @classmethod
    def _norm_open(cls, raw: object) -> tuple[Symbol, ...]:
        if isinstance(raw, list | tuple):
            return tuple(parse_symbol(str(item)) for item in raw)
        raise ValueError("open_order_symbols must be a sequence")

    @model_validator(mode="after")
    def _unique_positions(self) -> Self:
        seen: set[Symbol] = set()
        for pos in self.positions:
            if pos.symbol in seen:
                raise ValueError(f"duplicate position symbol: {pos.symbol}")
            seen.add(pos.symbol)
        return self

    @field_serializer("cash", "equity_high_water_mark")
    def _ser_dec(self, value: Decimal) -> str:
        return format(value, "f")


class DecisionResponse(BaseModel):
    """Complete post-close decision envelope returned by ToldYou-Brain ``POST /v1/decisions``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["0.2"] = CONTRACT_SCHEMA_VERSION
    run_id: str = Field(min_length=1)
    session_as_of: date
    created_at: datetime
    valid_until: datetime
    profile_name: str = Field(min_length=1)
    profile_version: str = Field(min_length=1)
    profile_fingerprint: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    snapshot_id: str = Field(min_length=1)
    data_quality_grade: QualityGrade
    regime_bullish: bool
    equity: Decimal = Field(gt=0)
    cash: Decimal = Field(ge=0)
    next_equity_high_water_mark: Decimal = Field(gt=0)
    breaker_active: bool
    rerisk_step: int = Field(ge=0, le=10)
    exposure_cap: Decimal = Field(ge=0, le=1)
    intents: tuple[OrderIntent, ...] = ()
    target_stops: tuple[StopSyncInstruction, ...] = ()
    notes: tuple[str, ...] = ()

    @field_validator("equity", "cash", "next_equity_high_water_mark", "exposure_cap", mode="before")
    @classmethod
    def _no_float(cls, value: object) -> Decimal:
        return _strict_dec(value)

    @model_validator(mode="after")
    def _check_envelope(self) -> Self:
        if self.created_at.tzinfo is None or self.valid_until.tzinfo is None:
            raise ValueError("created_at and valid_until must be timezone-aware")
        if self.valid_until <= self.created_at:
            raise ValueError("valid_until must be after created_at")
        seen_stops: set[Symbol] = set()
        for stop in self.target_stops:
            if stop.symbol in seen_stops:
                raise ValueError(f"duplicate target_stops symbol: {stop.symbol}")
            seen_stops.add(stop.symbol)
        return self

    @field_serializer("equity", "cash", "next_equity_high_water_mark", "exposure_cap")
    def _ser_dec(self, value: Decimal) -> str:
        return format(value, "f")


class HealthResponse(BaseModel):
    """Payload returned by ToldYou-Brain ``GET /v1/health``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["ok", "degraded"]
    service_version: str = Field(min_length=1)
    schema_version: Literal["0.2"] = CONTRACT_SCHEMA_VERSION
    profile_name: str = Field(min_length=1)
    profile_version: str = Field(min_length=1)
    profile_fingerprint: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    snapshot_id: str = Field(min_length=1)
    data_quality_grade: QualityGrade
    snapshot_last_session: date
    expected_nyse_session: date
    is_snapshot_fresh: bool


__all__ = [
    "CONTRACT_SCHEMA_VERSION",
    "AccountSnapshot",
    "DecisionResponse",
    "HealthResponse",
    "IntentReason",
    "OrderIntent",
    "OrderType",
    "PositionRecord",
    "PositionStage",
    "StopSyncInstruction",
]
