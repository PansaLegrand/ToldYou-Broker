"""Layer 3: pure 12-rule independent pre-trade RiskGate (docs/safety.md, zero I/O or clock)."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from toldyou_broker.config import BrokerConfig, verify_mode_port_account
from toldyou_broker.contracts import DecisionResponse, OrderIntent, StopSyncInstruction
from toldyou_broker.core import (
    ExecutionMode,
    QualityGrade,
    Rounding,
    Side,
    Symbol,
    TripleLockError,
    collar_buy_limit,
    round_to_tick,
)


class SafetyCheckId(StrEnum):
    TRIPLE_LOCK = "TRIPLE-LOCK"
    SAFE_01 = "SAFE-01"  # Kill switch clear
    SAFE_02 = "SAFE-02"  # Daily loss limit
    SAFE_03 = "SAFE-03"  # Profile & fingerprint lock
    SAFE_04 = "SAFE-04"  # NYSE session freshness & expiry
    SAFE_05 = "SAFE-05"  # Data quality grade for mode
    SAFE_06 = "SAFE-06"  # Clean order book (no unexpected working orders)
    SAFE_07 = "SAFE-07"  # Single-session gross turnover cap
    SAFE_08 = "SAFE-08"  # Mandatory protective stop within max distance
    SAFE_09 = "SAFE-09"  # Max risk-at-stop at worst collared fill
    SAFE_10 = "SAFE-10"  # Max single-order & post-trade position notional
    SAFE_11 = "SAFE-11"  # Hard cash floor & zero-margin guard
    SAFE_12 = "SAFE-12"  # No accidental shorting on SELL
    STOP_MONOTONIC = "STOP-MONOTONIC"  # Upward-only stop ratchet clamp


class BrokerSafetyContext(BaseModel):
    """Snapshot of reconciled IBKR + local state fed into the pure ``RiskGate``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    connected_account_id: str = Field(min_length=1)
    cash_usd: Decimal
    net_liquidation_usd: Decimal
    prior_close_equity_usd: Decimal = Field(gt=0)
    held_shares: dict[Symbol, int] = Field(default_factory=dict)
    mark_prices: dict[Symbol, Decimal] = Field(default_factory=dict)
    resting_stop_prices: dict[Symbol, Decimal] = Field(default_factory=dict)
    unexpected_open_orders: tuple[str, ...] = ()
    kill_switch_tier: Literal[0, 1, 2, 3] = 0
    kill_switch_file_present: bool = False
    live_risk_env_accepted: bool = False


class SafetyViolation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    check_id: SafetyCheckId
    symbol: Symbol | None = None
    message: str


class ApprovedSellIntent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    intent: OrderIntent
    approved_quantity: int = Field(gt=0)


class ApprovedBuyIntent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    intent: OrderIntent
    order_style: Literal["OPG_LMT", "MOO"]
    collar_limit_price: Decimal | None = Field(default=None, gt=0)
    notional_at_collar: Decimal = Field(gt=0)
    risk_pct_at_collar: Decimal = Field(ge=0)


class ApprovedStopSync(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    instruction: StopSyncInstruction
    effective_stop_price: Decimal = Field(gt=0)
    clamped_monotonic: bool = False


class RiskGateResult(BaseModel):
    """Deterministic output of ``evaluate_safety_gate``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cycle_halted: bool
    buys_blocked: bool
    latch_kill_switch_tier: Literal[0, 1, 2] = 0
    approved_sells: tuple[ApprovedSellIntent, ...] = ()
    approved_buys: tuple[ApprovedBuyIntent, ...] = ()
    approved_stops: tuple[ApprovedStopSync, ...] = ()
    violations: tuple[SafetyViolation, ...] = ()


def _check_triple_lock_and_cycle(
    ctx: BrokerSafetyContext,
    decision: DecisionResponse,
    config: BrokerConfig,
    now_utc: datetime,
    expected_nyse_session: date,
) -> list[SafetyViolation]:
    """Evaluate cycle-wide hard blockers (Triple Lock + ``SAFE-03..SAFE-07``)."""
    violations: list[SafetyViolation] = []

    # 0. Post-handshake Mode-Port-Account Triple Lock.
    if ctx.connected_account_id != config.ibkr.account_id:
        violations.append(
            SafetyViolation(
                check_id=SafetyCheckId.TRIPLE_LOCK,
                message=(
                    f"connected IB account {ctx.connected_account_id!r} != configured "
                    f"{config.ibkr.account_id!r}"
                ),
            )
        )
    try:
        verify_mode_port_account(config.broker.mode, config.ibkr.port, ctx.connected_account_id)
    except TripleLockError as exc:
        violations.append(SafetyViolation(check_id=SafetyCheckId.TRIPLE_LOCK, message=str(exc)))

    if config.broker.mode is ExecutionMode.LIVE and not ctx.live_risk_env_accepted:
        violations.append(
            SafetyViolation(
                check_id=SafetyCheckId.TRIPLE_LOCK,
                message="live mode requires I_ACCEPT_LIVE_TRADING_RISK=true",
            )
        )

    # SAFE-03: Profile & optional fingerprint lock.
    if decision.profile_name != config.brain.expected_profile:
        violations.append(
            SafetyViolation(
                check_id=SafetyCheckId.SAFE_03,
                message=(
                    f"decision profile {decision.profile_name!r} != expected "
                    f"{config.brain.expected_profile!r}"
                ),
            )
        )
    if (
        config.brain.expected_fingerprint is not None
        and decision.profile_fingerprint != config.brain.expected_fingerprint
    ):
        violations.append(
            SafetyViolation(
                check_id=SafetyCheckId.SAFE_03,
                message=(
                    f"decision fingerprint {decision.profile_fingerprint} != pinned "
                    f"{config.brain.expected_fingerprint}"
                ),
            )
        )

    # SAFE-04: NYSE session freshness & valid_until expiry.
    if decision.session_as_of != expected_nyse_session:
        violations.append(
            SafetyViolation(
                check_id=SafetyCheckId.SAFE_04,
                message=(
                    f"decision session_as_of {decision.session_as_of} != expected "
                    f"completed NYSE session {expected_nyse_session}"
                ),
            )
        )
    if now_utc >= decision.valid_until:
        violations.append(
            SafetyViolation(
                check_id=SafetyCheckId.SAFE_04,
                message=f"decision expired at {decision.valid_until.isoformat()}",
            )
        )

    # SAFE-05: Minimum data quality grade for execution mode.
    if (
        config.broker.mode is ExecutionMode.LIVE
        and decision.data_quality_grade is not QualityGrade.VALIDATED
    ):
        violations.append(
            SafetyViolation(
                check_id=SafetyCheckId.SAFE_05,
                message=(
                    f"live mode requires 'validated' data_quality_grade, got "
                    f"{decision.data_quality_grade.value!r}"
                ),
            )
        )

    # SAFE-06: Clean order book at IB.
    if ctx.unexpected_open_orders:
        violations.append(
            SafetyViolation(
                check_id=SafetyCheckId.SAFE_06,
                message=f"unexpected working orders at IB: {list(ctx.unexpected_open_orders)}",
            )
        )

    # SAFE-07: Single-session gross turnover sanity cap (and positive NetLiquidation).
    if ctx.net_liquidation_usd <= Decimal(0):
        violations.append(
            SafetyViolation(
                check_id=SafetyCheckId.SAFE_07,
                message=f"non-positive NetLiquidation: {ctx.net_liquidation_usd}",
            )
        )
    else:
        gross_notional = Decimal(0)
        for intent in decision.intents:
            ref_px = intent.reference_price or ctx.mark_prices.get(intent.symbol, Decimal(0))
            gross_notional += Decimal(intent.quantity) * ref_px
        turnover_pct = gross_notional / ctx.net_liquidation_usd
        if turnover_pct > config.safety.max_session_turnover_pct:
            violations.append(
                SafetyViolation(
                    check_id=SafetyCheckId.SAFE_07,
                    message=(
                        f"gross turnover {turnover_pct:.2%} exceeds safety cap "
                        f"{config.safety.max_session_turnover_pct:.2%}"
                    ),
                )
            )

    return violations


def evaluate_safety_gate(
    ctx: BrokerSafetyContext,
    decision: DecisionResponse,
    config: BrokerConfig,
    now_utc: datetime,
    expected_nyse_session: date,
) -> RiskGateResult:
    """Evaluate all 12 independent safety rules (`SAFE-01..12`) + monotonic stop ratchet."""
    if now_utc.tzinfo is None:
        raise ValueError("now_utc must be timezone-aware")

    hard_violations = _check_triple_lock_and_cycle(
        ctx=ctx,
        decision=decision,
        config=config,
        now_utc=now_utc,
        expected_nyse_session=expected_nyse_session,
    )
    if hard_violations:
        return RiskGateResult(
            cycle_halted=True,
            buys_blocked=True,
            violations=tuple(hard_violations),
        )

    violations: list[SafetyViolation] = []
    buys_blocked = False
    latch_tier: Literal[0, 1, 2] = 0

    # SAFE-01: Kill switch latch or sentinel file.
    if ctx.kill_switch_tier > 0 or ctx.kill_switch_file_present:
        buys_blocked = True
        violations.append(
            SafetyViolation(
                check_id=SafetyCheckId.SAFE_01,
                message=(
                    f"kill switch active (tier={ctx.kill_switch_tier}, "
                    f"file={ctx.kill_switch_file_present}); blocking BUY entries"
                ),
            )
        )

    # SAFE-02: Daily loss limit vs prior NYSE close equity.
    daily_drop = (ctx.prior_close_equity_usd - ctx.net_liquidation_usd) / ctx.prior_close_equity_usd
    if daily_drop > config.safety.max_daily_loss_pct:
        buys_blocked = True
        latch_tier = 2
        violations.append(
            SafetyViolation(
                check_id=SafetyCheckId.SAFE_02,
                message=(
                    f"daily equity drop {daily_drop:.2%} exceeds max_daily_loss_pct "
                    f"{config.safety.max_daily_loss_pct:.2%}; latching Tier-2 kill switch"
                ),
            )
        )

    remaining_held: dict[Symbol, int] = dict(ctx.held_shares)
    projected_cash = ctx.cash_usd
    approved_sells: list[ApprovedSellIntent] = []

    # 1. Evaluate SELL intents first (SAFE-12: never go net short; sells replenish projected cash).
    for intent in decision.intents:
        if intent.side is not Side.SELL:
            continue
        avail = remaining_held.get(intent.symbol, 0)
        if avail <= 0:
            violations.append(
                SafetyViolation(
                    check_id=SafetyCheckId.SAFE_12,
                    symbol=intent.symbol,
                    message=f"rejected SELL {intent.quantity} {intent.symbol}: 0 shares held at IB",
                )
            )
            continue
        if intent.quantity > avail:
            violations.append(
                SafetyViolation(
                    check_id=SafetyCheckId.SAFE_12,
                    symbol=intent.symbol,
                    message=(
                        f"clamped SELL {intent.symbol} from {intent.quantity} to held {avail} "
                        "to prevent shorting"
                    ),
                )
            )
            sell_qty = avail
        else:
            sell_qty = intent.quantity

        remaining_held[intent.symbol] = avail - sell_qty
        est_px = intent.reference_price or ctx.mark_prices.get(intent.symbol, Decimal(0))
        projected_cash += Decimal(sell_qty) * est_px
        approved_sells.append(ApprovedSellIntent(intent=intent, approved_quantity=sell_qty))

    # 2. Evaluate BUY intents (SAFE-08..SAFE-11).
    approved_buys: list[ApprovedBuyIntent] = []
    approved_buy_symbols: set[Symbol] = set()
    min_cash_required = ctx.net_liquidation_usd * config.safety.min_cash_floor_pct

    for intent in decision.intents:
        if intent.side is not Side.BUY:
            continue
        if buys_blocked:
            continue

        ref_px = intent.reference_price
        stop_px = intent.protective_stop
        if ref_px is None or stop_px is None or stop_px >= ref_px:
            violations.append(
                SafetyViolation(
                    check_id=SafetyCheckId.SAFE_08,
                    symbol=intent.symbol,
                    message=(
                        "BUY missing valid reference_price or protective_stop < reference_price"
                    ),
                )
            )
            continue

        stop_dist_pct = (ref_px - stop_px) / ref_px
        if stop_dist_pct > config.safety.max_stop_distance_pct:
            violations.append(
                SafetyViolation(
                    check_id=SafetyCheckId.SAFE_08,
                    symbol=intent.symbol,
                    message=(
                        f"stop distance {stop_dist_pct:.2%} exceeds max_stop_distance_pct "
                        f"{config.safety.max_stop_distance_pct:.2%}"
                    ),
                )
            )
            continue

        if config.execution.entry_order_style == "opg_collared_limit":
            collar_val = collar_buy_limit(ref_px, config.execution.max_entry_gap_bps)
            collar_px: Decimal | None = collar_val
            worst_fill_px: Decimal = collar_val
            style: Literal["OPG_LMT", "MOO"] = "OPG_LMT"
        else:
            collar_px = None
            worst_fill_px = ref_px
            style = "MOO"

        # SAFE-09: Max risk-at-stop evaluated at worst collared fill price.
        risk_dollars = Decimal(intent.quantity) * (worst_fill_px - stop_px)
        risk_pct = risk_dollars / ctx.net_liquidation_usd
        if risk_pct > config.safety.max_risk_per_order_pct:
            violations.append(
                SafetyViolation(
                    check_id=SafetyCheckId.SAFE_09,
                    symbol=intent.symbol,
                    message=(
                        f"risk at collar {risk_pct:.2%} exceeds max_risk_per_order_pct "
                        f"{config.safety.max_risk_per_order_pct:.2%}"
                    ),
                )
            )
            continue

        # SAFE-10: Max single-order & post-trade position notional.
        order_notional = Decimal(intent.quantity) * worst_fill_px
        existing_notional = Decimal(remaining_held.get(intent.symbol, 0)) * ctx.mark_prices.get(
            intent.symbol, ref_px
        )
        post_wt = (existing_notional + order_notional) / ctx.net_liquidation_usd
        if post_wt > config.safety.max_position_pct:
            violations.append(
                SafetyViolation(
                    check_id=SafetyCheckId.SAFE_10,
                    symbol=intent.symbol,
                    message=(
                        f"post-trade weight {post_wt:.2%} exceeds max_position_pct "
                        f"{config.safety.max_position_pct:.2%}"
                    ),
                )
            )
            continue

        # SAFE-11: Hard cash floor & zero-margin guard.
        post_buy_cash = projected_cash - order_notional
        if ctx.cash_usd < Decimal(0) or post_buy_cash < min_cash_required:
            violations.append(
                SafetyViolation(
                    check_id=SafetyCheckId.SAFE_11,
                    symbol=intent.symbol,
                    message=(
                        f"post-buy cash ${post_buy_cash:.2f} would breach hard cash floor "
                        f"${min_cash_required:.2f} ({config.safety.min_cash_floor_pct:.0%})"
                    ),
                )
            )
            continue

        projected_cash = post_buy_cash
        remaining_held[intent.symbol] = remaining_held.get(intent.symbol, 0) + intent.quantity
        approved_buy_symbols.add(intent.symbol)
        approved_buys.append(
            ApprovedBuyIntent(
                intent=intent,
                order_style=style,
                collar_limit_price=collar_px,
                notional_at_collar=order_notional.quantize(Decimal("0.01")),
                risk_pct_at_collar=risk_pct.quantize(Decimal("0.0001")),
            )
        )

    # 3. Evaluate target GTC stop instructions (enforcing upward-only monotonic ratchet on longs).
    approved_stops: list[ApprovedStopSync] = []
    for stop in decision.target_stops:
        if stop.reason == "new_entry_stop" and stop.symbol not in approved_buy_symbols:
            # Corresponding BUY entry was blocked by SAFE-01..11 -> do not stage orphan stop.
            continue

        tick_stop = round_to_tick(stop.stop_price, Rounding.DOWN)
        cur_ib_stop = ctx.resting_stop_prices.get(stop.symbol)
        clamped = False
        if cur_ib_stop is not None and tick_stop < cur_ib_stop:
            clamped = True
            violations.append(
                SafetyViolation(
                    check_id=SafetyCheckId.STOP_MONOTONIC,
                    symbol=stop.symbol,
                    message=(
                        f"clamped downward stop proposal {tick_stop:.2f} to active IB stop "
                        f"{cur_ib_stop:.2f}"
                    ),
                )
            )
            tick_stop = cur_ib_stop

        approved_stops.append(
            ApprovedStopSync(
                instruction=stop,
                effective_stop_price=tick_stop,
                clamped_monotonic=clamped,
            )
        )

    return RiskGateResult(
        cycle_halted=False,
        buys_blocked=buys_blocked,
        latch_kill_switch_tier=latch_tier,
        approved_sells=tuple(approved_sells),
        approved_buys=tuple(approved_buys),
        approved_stops=tuple(approved_stops),
        violations=tuple(violations),
    )


__all__ = [
    "ApprovedBuyIntent",
    "ApprovedSellIntent",
    "ApprovedStopSync",
    "BrokerSafetyContext",
    "RiskGateResult",
    "SafetyCheckId",
    "SafetyViolation",
    "evaluate_safety_gate",
]
