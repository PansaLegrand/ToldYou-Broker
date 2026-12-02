"""Phase 2b tests: pure 12-rule RiskGate (SAFE-01..12), monotonic stops, and Hypothesis fuzzing."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from toldyou_broker.config import load_config
from toldyou_broker.contracts import (
    DecisionResponse,
    IntentReason,
    OrderIntent,
    OrderType,
    PositionStage,
    StopSyncInstruction,
)
from toldyou_broker.core import ExecutionMode, QualityGrade, Side, parse_symbol
from toldyou_broker.safety import (
    BrokerSafetyContext,
    SafetyCheckId,
    evaluate_safety_gate,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PAPER_CFG = load_config(REPO_ROOT / "configs" / "paper-mac.toml")
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "contracts_v02"
GOLDEN_DECISION = DecisionResponse.model_validate_json(
    (FIXTURES / "sample_decision.json").read_text(encoding="utf-8")
)
NOW_POST_CLOSE = datetime(2026, 11, 30, 21, 35, tzinfo=UTC)


def _clean_ctx(**overrides: object) -> BrokerSafetyContext:
    base: dict[str, object] = {
        "connected_account_id": "DU0000000",
        "cash_usd": Decimal("100000.00"),
        "net_liquidation_usd": Decimal("100000.00"),
        "prior_close_equity_usd": Decimal("100000.00"),
    }
    base.update(overrides)
    return BrokerSafetyContext.model_validate(base)


def test_golden_core70_wise_decision_passes_all_12_checks() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        evaluate_safety_gate(
            _clean_ctx(),
            GOLDEN_DECISION,
            PAPER_CFG,
            datetime(2026, 11, 30, 21, 35),  # noqa: DTZ001
            date(2026, 11, 30),
        )

    res = evaluate_safety_gate(
        ctx=_clean_ctx(),
        decision=GOLDEN_DECISION,
        config=PAPER_CFG,
        now_utc=NOW_POST_CLOSE,
        expected_nyse_session=date(2026, 11, 30),
    )
    assert res.cycle_halted is False
    assert res.buys_blocked is False
    assert res.violations == ()
    assert len(res.approved_buys) == 7
    assert len(res.approved_stops) == 7
    assert all(
        b.order_style == "OPG_LMT" and b.collar_limit_price is not None for b in res.approved_buys
    )


def test_cycle_level_hard_blockers_triple_lock_and_safe_03_to_07() -> None:
    # 1. TRIPLE-LOCK: connected live U* account on paper config -> immediate cycle halt!
    r_lock = evaluate_safety_gate(
        _clean_ctx(connected_account_id="U9999999"),
        GOLDEN_DECISION,
        PAPER_CFG,
        NOW_POST_CLOSE,
        date(2026, 11, 30),
    )
    assert r_lock.cycle_halted is True
    assert any(v.check_id is SafetyCheckId.TRIPLE_LOCK for v in r_lock.violations)

    # Live config without I_ACCEPT_LIVE_TRADING_RISK or with prototype grade -> SAFE-05!
    live_cfg = PAPER_CFG.model_copy(
        update={
            "broker": PAPER_CFG.broker.model_copy(update={"mode": ExecutionMode.LIVE}),
            "ibkr": PAPER_CFG.ibkr.model_copy(update={"port": 4001, "account_id": "U1234567"}),
        }
    )
    r_live = evaluate_safety_gate(
        _clean_ctx(connected_account_id="U1234567", live_risk_env_accepted=False),
        GOLDEN_DECISION,
        live_cfg,
        NOW_POST_CLOSE,
        date(2026, 11, 30),
    )
    assert r_live.cycle_halted is True
    check_ids = {v.check_id for v in r_live.violations}
    assert SafetyCheckId.TRIPLE_LOCK in check_ids
    assert SafetyCheckId.SAFE_05 in check_ids

    # 2. SAFE-03: Profile & fingerprint mismatch.
    wrong_fp_cfg = PAPER_CFG.model_copy(
        update={
            "brain": PAPER_CFG.brain.model_copy(
                update={
                    "expected_profile": "other-prof",
                    "expected_fingerprint": "sha256:" + "0" * 64,
                }
            )
        }
    )
    r_03 = evaluate_safety_gate(
        _clean_ctx(), GOLDEN_DECISION, wrong_fp_cfg, NOW_POST_CLOSE, date(2026, 11, 30)
    )
    assert r_03.cycle_halted is True
    assert sum(1 for v in r_03.violations if v.check_id is SafetyCheckId.SAFE_03) == 2

    # 3. SAFE-04: Stale session_as_of or expired valid_until.
    r_04 = evaluate_safety_gate(
        _clean_ctx(),
        GOLDEN_DECISION,
        PAPER_CFG,
        GOLDEN_DECISION.valid_until + timedelta(minutes=1),
        date(2026, 12, 1),
    )
    assert r_04.cycle_halted is True
    assert sum(1 for v in r_04.violations if v.check_id is SafetyCheckId.SAFE_04) == 2

    # 4. SAFE-06: Unexpected open orders at IB.
    r_06 = evaluate_safety_gate(
        _clean_ctx(unexpected_open_orders=("TSLA BUY 10 LMT",)),
        GOLDEN_DECISION,
        PAPER_CFG,
        NOW_POST_CLOSE,
        date(2026, 11, 30),
    )
    assert r_06.cycle_halted is True
    assert r_06.violations[0].check_id is SafetyCheckId.SAFE_06

    # 5. SAFE-07: Turnover cap exceeded or zero NetLiquidation.
    tight_turn_cfg = PAPER_CFG.model_copy(
        update={
            "safety": PAPER_CFG.safety.model_copy(
                update={"max_session_turnover_pct": Decimal("0.10")}
            )
        }
    )
    r_07 = evaluate_safety_gate(
        _clean_ctx(), GOLDEN_DECISION, tight_turn_cfg, NOW_POST_CLOSE, date(2026, 11, 30)
    )
    assert r_07.cycle_halted is True
    assert r_07.violations[0].check_id is SafetyCheckId.SAFE_07

    r_zero_eq = evaluate_safety_gate(
        _clean_ctx(net_liquidation_usd=Decimal(0)),
        GOLDEN_DECISION,
        PAPER_CFG,
        NOW_POST_CLOSE,
        date(2026, 11, 30),
    )
    assert r_zero_eq.cycle_halted is True


def test_per_order_checks_safe_01_02_08_to_12_and_monotonic_ratchet() -> None:
    t0 = datetime(2026, 11, 30, 21, 30, tzinfo=UTC)
    t1 = t0 + timedelta(hours=23)
    fp = GOLDEN_DECISION.profile_fingerprint

    sells_and_buys = (
        # SELL 50 AAPL when only 30 held -> SAFE-12 clamps to 30!
        OrderIntent(
            intent_id="s-aapl",
            run_id="r1",
            session=date(2026, 11, 30),
            created_at=t0,
            valid_until=t1,
            symbol=parse_symbol("AAPL"),
            side=Side.SELL,
            quantity=50,
            order_type=OrderType.MARKET,
            reference_price=Decimal("200.00"),
            reason=IntentReason.TRAIL_STOP,
            rationale="exit",
            strategy="s",
        ),
        # SELL 10 MSFT when 0 held -> SAFE-12 rejects!
        OrderIntent(
            intent_id="s-msft",
            run_id="r1",
            session=date(2026, 11, 30),
            created_at=t0,
            valid_until=t1,
            symbol=parse_symbol("MSFT"),
            side=Side.SELL,
            quantity=10,
            order_type=OrderType.MARKET,
            reference_price=Decimal("400.00"),
            reason=IntentReason.THESIS_STOP,
            rationale="exit",
            strategy="s",
        ),
        # BUY missing stop -> SAFE-08!
        OrderIntent(
            intent_id="b-nostop",
            run_id="r1",
            session=date(2026, 11, 30),
            created_at=t0,
            valid_until=t1,
            symbol=parse_symbol("GOOGL"),
            side=Side.BUY,
            quantity=10,
            order_type=OrderType.MARKET,
            reference_price=Decimal("180.00"),
            reason=IntentReason.ENTRY,
            rationale="buy",
            strategy="s",
        ),
        # BUY stop too wide (30% > 18%) -> SAFE-08!
        OrderIntent(
            intent_id="b-widestop",
            run_id="r1",
            session=date(2026, 11, 30),
            created_at=t0,
            valid_until=t1,
            symbol=parse_symbol("AMZN"),
            side=Side.BUY,
            quantity=10,
            order_type=OrderType.MARKET,
            reference_price=Decimal("200.00"),
            protective_stop=Decimal("140.00"),
            reason=IntentReason.ENTRY,
            rationale="buy",
            strategy="s",
        ),
        # BUY risk > 0.90% -> SAFE-09!
        OrderIntent(
            intent_id="b-bigrisk",
            run_id="r1",
            session=date(2026, 11, 30),
            created_at=t0,
            valid_until=t1,
            symbol=parse_symbol("META"),
            side=Side.BUY,
            quantity=100,
            order_type=OrderType.MARKET,
            reference_price=Decimal("100.00"),
            protective_stop=Decimal("88.00"),
            reason=IntentReason.ENTRY,
            rationale="buy",
            strategy="s",
        ),
        # BUY weight > 12% -> SAFE-10!
        OrderIntent(
            intent_id="b-bigwt",
            run_id="r1",
            session=date(2026, 11, 30),
            created_at=t0,
            valid_until=t1,
            symbol=parse_symbol("JPM"),
            side=Side.BUY,
            quantity=130,
            order_type=OrderType.MARKET,
            reference_price=Decimal("100.00"),
            protective_stop=Decimal("99.00"),
            reason=IntentReason.ENTRY,
            rationale="buy",
            strategy="s",
        ),
        # BUY breaching 28% cash floor -> SAFE-11!
        OrderIntent(
            intent_id="b-cashfloor",
            run_id="r1",
            session=date(2026, 11, 30),
            created_at=t0,
            valid_until=t1,
            symbol=parse_symbol("COST"),
            side=Side.BUY,
            quantity=100,
            order_type=OrderType.MARKET,
            reference_price=Decimal("100.00"),
            protective_stop=Decimal("95.00"),
            reason=IntentReason.ENTRY,
            rationale="buy",
            strategy="s",
        ),
    )
    target_stops = (
        # Surviving NVDA stop proposed at 130.00 while IB rests at 135.00 -> clamped to 135.00!
        StopSyncInstruction(
            symbol=parse_symbol("NVDA"),
            sector="technology",
            target_quantity=50,
            stop_price=Decimal("130.00"),
            stage=PositionStage.RUNNER,
            sessions_held=25,
            highest_close=Decimal("150.00"),
            reason="keep_stop",
        ),
        # Rejected BUY COST's new_entry_stop must be dropped automatically!
        StopSyncInstruction(
            symbol=parse_symbol("COST"),
            sector="consumer-staples",
            target_quantity=100,
            stop_price=Decimal("95.00"),
            stage=PositionStage.ENTERED,
            sessions_held=0,
            highest_close=Decimal("100.00"),
            reason="new_entry_stop",
        ),
    )
    dec = DecisionResponse(
        run_id="r1",
        session_as_of=date(2026, 11, 30),
        created_at=t0,
        valid_until=t1,
        profile_name="core70-wise",
        profile_version="0.2.0",
        profile_fingerprint=fp,
        snapshot_id="snap-1",
        data_quality_grade=QualityGrade.PROTOTYPE,
        regime_bullish=True,
        equity=Decimal("100000.00"),
        cash=Decimal("25000.00"),
        next_equity_high_water_mark=Decimal("100000.00"),
        breaker_active=False,
        rerisk_step=0,
        exposure_cap=Decimal("0.70"),
        intents=sells_and_buys,
        target_stops=target_stops,
    )

    ctx = _clean_ctx(
        cash_usd=Decimal("25000.00"),
        net_liquidation_usd=Decimal("100000.00"),
        held_shares={parse_symbol("AAPL"): 30, parse_symbol("NVDA"): 50},
        resting_stop_prices={parse_symbol("NVDA"): Decimal("135.00")},
    )
    res = evaluate_safety_gate(ctx, dec, PAPER_CFG, NOW_POST_CLOSE, date(2026, 11, 30))

    assert len(res.approved_sells) == 1
    assert res.approved_sells[0].approved_quantity == 30
    assert res.approved_buys == ()
    assert len(res.approved_stops) == 1
    assert res.approved_stops[0].effective_stop_price == Decimal("135.00")
    assert res.approved_stops[0].clamped_monotonic is True

    found_checks = {v.check_id for v in res.violations}
    assert {
        SafetyCheckId.SAFE_08,
        SafetyCheckId.SAFE_09,
        SafetyCheckId.SAFE_10,
        SafetyCheckId.SAFE_11,
        SafetyCheckId.SAFE_12,
        SafetyCheckId.STOP_MONOTONIC,
    }.issubset(found_checks)

    # SAFE-01 & SAFE-02: kill switch + >2.5% drop blocks BUYs while allowing SELLs!
    loss_ctx = ctx.model_copy(
        update={
            "net_liquidation_usd": Decimal("96000.00"),
            "prior_close_equity_usd": Decimal("100000.00"),
            "kill_switch_file_present": True,
        }
    )
    moo_cfg = PAPER_CFG.model_copy(
        update={"execution": PAPER_CFG.execution.model_copy(update={"entry_order_style": "moo"})}
    )
    res_loss = evaluate_safety_gate(loss_ctx, dec, moo_cfg, NOW_POST_CLOSE, date(2026, 11, 30))
    assert res_loss.buys_blocked is True
    assert res_loss.latch_kill_switch_tier == 2
    assert len(res_loss.approved_sells) == 1


@settings(max_examples=80)
@given(
    cash=st.decimals(
        min_value=Decimal("-5000"), max_value=Decimal("100000"), allow_nan=False, places=2
    ),
    qty=st.integers(min_value=1, max_value=300),
    ref_px=st.decimals(
        min_value=Decimal("20"), max_value=Decimal("500"), allow_nan=False, places=2
    ),
    stop_pct=st.decimals(
        min_value=Decimal("0.01"), max_value=Decimal("0.30"), allow_nan=False, places=3
    ),
    ib_stop=st.decimals(
        min_value=Decimal("50"), max_value=Decimal("200"), allow_nan=False, places=2
    ),
    brain_stop=st.decimals(
        min_value=Decimal("50"), max_value=Decimal("200"), allow_nan=False, places=2
    ),
)
def test_property_risk_gate_never_violates_cash_floor_risk_cap_or_monotonic_stop(
    cash: Decimal,
    qty: int,
    ref_px: Decimal,
    stop_pct: Decimal,
    ib_stop: Decimal,
    brain_stop: Decimal,
) -> None:
    t0 = datetime(2026, 11, 30, 21, 30, tzinfo=UTC)
    t1 = t0 + timedelta(hours=23)
    eq = Decimal("100000.00")
    stop_px = (ref_px * (Decimal(1) - stop_pct)).quantize(Decimal("0.01"))
    if stop_px <= Decimal(0) or stop_px >= ref_px:
        return

    buy = OrderIntent(
        intent_id="fuzz-buy",
        run_id="fuzz",
        session=date(2026, 11, 30),
        created_at=t0,
        valid_until=t1,
        symbol=parse_symbol("AAPL"),
        side=Side.BUY,
        quantity=qty,
        order_type=OrderType.MARKET,
        reference_price=ref_px,
        protective_stop=stop_px,
        reason=IntentReason.ENTRY,
        rationale="fuzz",
        strategy="s",
    )
    nvda_stop = StopSyncInstruction(
        symbol=parse_symbol("NVDA"),
        sector="technology",
        target_quantity=10,
        stop_price=brain_stop,
        stage=PositionStage.RUNNER,
        sessions_held=10,
        highest_close=Decimal("250.00"),
    )
    dec = DecisionResponse(
        run_id="fuzz",
        session_as_of=date(2026, 11, 30),
        created_at=t0,
        valid_until=t1,
        profile_name="core70-wise",
        profile_version="0.2.0",
        profile_fingerprint=GOLDEN_DECISION.profile_fingerprint,
        snapshot_id="snap-1",
        data_quality_grade=QualityGrade.PROTOTYPE,
        regime_bullish=True,
        equity=eq,
        cash=max(Decimal(0), cash),
        next_equity_high_water_mark=eq,
        breaker_active=False,
        rerisk_step=0,
        exposure_cap=Decimal("0.70"),
        intents=(buy,),
        target_stops=(nvda_stop,),
    )
    ctx = _clean_ctx(
        cash_usd=cash,
        net_liquidation_usd=eq,
        held_shares={parse_symbol("NVDA"): 10},
        resting_stop_prices={parse_symbol("NVDA"): ib_stop},
    )
    res = evaluate_safety_gate(ctx, dec, PAPER_CFG, NOW_POST_CLOSE, date(2026, 11, 30))

    for approved in res.approved_buys:
        assert cash >= Decimal(0)
        assert cash - approved.notional_at_collar >= eq * PAPER_CFG.safety.min_cash_floor_pct
        assert approved.risk_pct_at_collar <= PAPER_CFG.safety.max_risk_per_order_pct
        assert approved.notional_at_collar / eq <= PAPER_CFG.safety.max_position_pct

    for st_sync in res.approved_stops:
        if st_sync.instruction.symbol == parse_symbol("NVDA"):
            assert st_sync.effective_stop_price >= ib_stop
