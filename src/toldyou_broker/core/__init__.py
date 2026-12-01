"""Layer 0: Decimal tick math, canonical<->IBKR symbol normalization, and base errors."""

import re
from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal, InvalidOperation
from enum import StrEnum
from typing import NewType

Symbol = NewType("Symbol", str)

PENNY = Decimal("0.01")
SUBPENNY = Decimal("0.0001")
_BPS_DIVISOR = Decimal(10_000)
_SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,6}(?:\.[A-Z0-9]{1,2})?$")
_IBKR_SYMBOL_RE = re.compile(r"^[A-Z0-9]{1,6}(?: [A-Z0-9]{1,2})?$")


class BrokerError(Exception):
    """Base error for all ToldYou-Broker domain and operational failures."""


class ConfigError(BrokerError):
    """Execution profile failed schema or Mode-Port-Account validation."""


class TripleLockError(BrokerError):
    """Connected IB account, port, or data grade violated paper/live isolation."""


class SafetyGateError(BrokerError):
    """Pre-trade risk gate blocked an unsafe execution cycle or order."""


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class ExecutionMode(StrEnum):
    PAPER = "paper"
    LIVE = "live"


class QualityGrade(StrEnum):
    PROTOTYPE = "prototype"
    RESEARCH = "research"
    VALIDATED = "validated"


class Rounding(StrEnum):
    DOWN = "down"
    UP = "up"
    NEAREST = "nearest"


_ROUND_MAP = {
    Rounding.DOWN: ROUND_DOWN,
    Rounding.UP: ROUND_UP,
    Rounding.NEAREST: ROUND_HALF_UP,
}


def to_decimal(value: Decimal | int | str) -> Decimal:
    """Convert exact string/int/Decimal to ``Decimal``; reject binary ``float``."""
    if isinstance(value, float):
        raise TypeError("binary float is forbidden for money/prices; pass Decimal or str")
    try:
        out = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(f"invalid decimal value: {value!r}") from exc
    if not out.is_finite():
        raise ValueError(f"non-finite decimal value: {value!r}")
    return out


def round_to_tick(price: Decimal, rounding: Rounding = Rounding.NEAREST) -> Decimal:
    """Round ``price`` to Reg NMS equity tick ($0.01 at/above $1.00, $0.0001 below $1.00)."""
    if price <= 0:
        raise ValueError(f"price must be positive, got {price}")
    mode = _ROUND_MAP[rounding]
    quantum = PENNY if price >= Decimal(1) else SUBPENNY
    rounded = price.quantize(quantum, rounding=mode)
    # Guard boundary crossing (e.g. 0.99996 rounded UP crosses 1.00 -> re-quantize to PENNY).
    if rounded >= Decimal(1) and quantum == SUBPENNY:
        return rounded.quantize(PENNY, rounding=mode)
    return rounded


def collar_buy_limit(reference_price: Decimal, max_gap_bps: int) -> Decimal:
    """Compute opening-auction BUY limit collar rounded DOWN to a valid Reg NMS tick."""
    if reference_price <= 0:
        raise ValueError("reference_price must be positive")
    if max_gap_bps < 0:
        raise ValueError("max_gap_bps must be >= 0")
    raw = reference_price * (Decimal(1) + Decimal(max_gap_bps) / _BPS_DIVISOR)
    return round_to_tick(raw, Rounding.DOWN)


def parse_symbol(raw: str) -> Symbol:
    """Validate and normalize canonical ticker (e.g. ``'brk.b'`` -> ``Symbol('BRK.B')``)."""
    cleaned = raw.strip().upper()
    if not _SYMBOL_RE.match(cleaned):
        raise ValueError(f"invalid canonical symbol: {raw!r}")
    return Symbol(cleaned)


def to_ibkr_symbol(symbol: Symbol) -> str:
    """Convert canonical symbol to IBKR ``Stock.symbol`` (``'BRK.B'`` -> ``'BRK B'``)."""
    return str(symbol).replace(".", " ")


def from_ibkr_symbol(ibkr_raw: str) -> Symbol:
    """Convert IBKR ``Stock.symbol`` back to canonical ``Symbol`` (``'BRK B'`` -> ``'BRK.B'``)."""
    cleaned = " ".join(ibkr_raw.strip().upper().split())
    if not _IBKR_SYMBOL_RE.match(cleaned):
        raise ValueError(f"invalid IBKR symbol: {ibkr_raw!r}")
    return parse_symbol(cleaned.replace(" ", "."))


__all__ = [
    "PENNY",
    "SUBPENNY",
    "BrokerError",
    "ConfigError",
    "ExecutionMode",
    "QualityGrade",
    "Rounding",
    "SafetyGateError",
    "Side",
    "Symbol",
    "TripleLockError",
    "collar_buy_limit",
    "from_ibkr_symbol",
    "parse_symbol",
    "round_to_tick",
    "to_decimal",
    "to_ibkr_symbol",
]
