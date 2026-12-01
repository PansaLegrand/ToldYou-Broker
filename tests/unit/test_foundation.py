"""Unit and property tests for ToldYou-Broker Phase 0 foundation."""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from toldyou_broker import __version__
from toldyou_broker.cli import main
from toldyou_broker.config import fingerprint, load_config, verify_mode_port_account
from toldyou_broker.contracts import (
    AccountSnapshot,
    DecisionResponse,
    HealthResponse,
    IntentReason,
    OrderIntent,
    OrderType,
    PositionRecord,
    PositionStage,
    StopSyncInstruction,
)
from toldyou_broker.core import (
    ConfigError,
    ExecutionMode,
    QualityGrade,
    Rounding,
    Side,
    TripleLockError,
    collar_buy_limit,
    from_ibkr_symbol,
    parse_symbol,
    round_to_tick,
    to_decimal,
    to_ibkr_symbol,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PAPER_CFG = REPO_ROOT / "configs" / "paper-mac.toml"


@given(
    root=st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ", min_size=1, max_size=5),
    share_cls=st.one_of(st.none(), st.sampled_from(["A", "B"])),
)
def test_canonical_ibkr_symbol_bijection(root: str, share_cls: str | None) -> None:
    raw = f"{root}.{share_cls}" if share_cls else root
    sym = parse_symbol(raw)
    ib_sym = to_ibkr_symbol(sym)
    assert "." not in ib_sym
    assert from_ibkr_symbol(ib_sym) == sym


def test_symbol_and_decimal_errors() -> None:
    assert to_ibkr_symbol(parse_symbol("brk.b")) == "BRK B"
    assert from_ibkr_symbol(" brk   b ") == parse_symbol("BRK.B")
    with pytest.raises(ValueError, match="invalid canonical"):
        parse_symbol("BAD..SYM")
    with pytest.raises(ValueError, match="invalid IBKR"):
        from_ibkr_symbol("BRK.B")
    with pytest.raises(TypeError, match="binary float"):
        to_decimal(1.25)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="invalid decimal"):
        to_decimal("not-a-number")
    with pytest.raises(ValueError, match="non-finite"):
        to_decimal("NaN")


@given(
    px=st.decimals(min_value=Decimal("0.05"), max_value=Decimal("5000"), allow_nan=False, places=5),
    bps=st.integers(min_value=0, max_value=500),
)
def test_collar_buy_limit_never_exceeds_raw_cap(px: Decimal, bps: int) -> None:
    collared = collar_buy_limit(px, bps)
    raw_cap = px * (Decimal(1) + Decimal(bps) / Decimal(10_000))
    assert collared <= raw_cap
    quantum = Decimal("0.01") if collared >= Decimal(1) else Decimal("0.0001")
    assert collared == collared.quantize(quantum)


def test_tick_rounding_edge_cases() -> None:
    assert round_to_tick(Decimal("0.99999"), Rounding.UP) == Decimal("1.00")
    assert round_to_tick(Decimal("0.54329"), Rounding.DOWN) == Decimal("0.5432")
    assert round_to_tick(Decimal("212.805"), Rounding.NEAREST) == Decimal("212.81")
    with pytest.raises(ValueError, match="positive"):
        round_to_tick(Decimal(0))
    with pytest.raises(ValueError, match="positive"):
        collar_buy_limit(Decimal(0), 100)
    with pytest.raises(ValueError, match=">= 0"):
        collar_buy_limit(Decimal(100), -1)


def test_mode_port_account_triple_lock_and_config_loader(tmp_path: Path) -> None:
    verify_mode_port_account(ExecutionMode.PAPER, 4002, "DU1234567")
    verify_mode_port_account(ExecutionMode.LIVE, 4001, "U1234567")

    with pytest.raises(TripleLockError, match="paper mode requires port"):
        verify_mode_port_account(ExecutionMode.PAPER, 4001, "DU1234567")
    with pytest.raises(TripleLockError, match="DU\\*/DF\\*"):
        verify_mode_port_account(ExecutionMode.PAPER, 4002, "U1234567")
    with pytest.raises(TripleLockError, match="live mode requires port"):
        verify_mode_port_account(ExecutionMode.LIVE, 4002, "U1234567")
    with pytest.raises(TripleLockError, match="U\\*/F\\*"):
        verify_mode_port_account(ExecutionMode.LIVE, 4001, "DU1234567")

    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("[broker\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid TOML"):
        load_config(bad_toml)

    bad_lock = tmp_path / "lock.toml"
    bad_lock.write_text(
        PAPER_CFG.read_text(encoding="utf-8").replace("port = 4002", "port = 4001"),
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="paper mode requires port"):
        load_config(bad_lock)


def test_contracts_v02_roundtrip_and_strict_rejections() -> None:
    t0 = datetime(2026, 12, 1, 21, 25, tzinfo=UTC)
    t1 = t0 + timedelta(hours=23)

    pos = PositionRecord(
        symbol=parse_symbol("NVDA"),
        sector="technology",
        quantity=65,
        entry_price=Decimal("132.40"),
        entry_session=date(2026, 10, 14),
        initial_stop=Decimal("119.20"),
        current_stop=Decimal("135.00"),
        stage=PositionStage.SCALED_OUT,
        sessions_held=34,
        highest_close=Decimal("148.90"),
    )
    snap = AccountSnapshot(
        as_of=date(2026, 12, 1),
        cash=Decimal("41250.35"),
        equity_high_water_mark=Decimal("104820.00"),
        open_order_symbols=(parse_symbol("BRK.B"),),
        positions=(pos,),
    )
    snap_json = snap.model_dump_json()
    assert '"41250.35"' in snap_json
    assert AccountSnapshot.model_validate_json(snap_json) == snap

    intent = OrderIntent(
        intent_id="live-core70-wise-2026-12-01-AAPL-001",
        run_id="live-core70-wise-2026-12-01",
        session=date(2026, 12, 1),
        created_at=t0,
        valid_until=t1,
        symbol=parse_symbol("AAPL"),
        side=Side.BUY,
        quantity=38,
        order_type=OrderType.MARKET,
        reference_price=Decimal("229.87"),
        protective_stop=Decimal("212.80"),
        reason=IntentReason.ENTRY,
        rationale="uptrend entry",
        risk_at_stop_pct_equity=Decimal("0.0060"),
        strategy="core70-wise/trend-momentum",
    )
    stop_sync = StopSyncInstruction(
        symbol=parse_symbol("NVDA"),
        sector="technology",
        target_quantity=65,
        stop_price=Decimal("138.40"),
        stage=PositionStage.RUNNER,
        sessions_held=35,
        highest_close=Decimal("151.20"),
    )
    fp = "sha256:" + "a" * 64
    resp = DecisionResponse(
        run_id="live-core70-wise-2026-12-01",
        session_as_of=date(2026, 12, 1),
        created_at=t0,
        valid_until=t1,
        profile_name="core70-wise",
        profile_version="0.2.0",
        profile_fingerprint=fp,
        snapshot_id="snap-30d5e1f9bd1b01bf",
        data_quality_grade=QualityGrade.PROTOTYPE,
        regime_bullish=True,
        equity=Decimal("105435.85"),
        cash=Decimal("41250.35"),
        next_equity_high_water_mark=Decimal("105435.85"),
        breaker_active=False,
        rerisk_step=0,
        exposure_cap=Decimal("0.70"),
        intents=(intent,),
        target_stops=(stop_sync,),
        notes=("ok",),
    )
    assert DecisionResponse.model_validate_json(resp.model_dump_json()) == resp

    health = HealthResponse(
        status="ok",
        service_version="0.0.1",
        profile_name="core70-wise",
        profile_version="0.2.0",
        profile_fingerprint=fp,
        snapshot_id="snap-30d5e1f9bd1b01bf",
        data_quality_grade=QualityGrade.PROTOTYPE,
        snapshot_last_session=date(2026, 12, 1),
        expected_nyse_session=date(2026, 12, 1),
        is_snapshot_fresh=True,
    )
    assert HealthResponse.model_validate_json(health.model_dump_json()) == health

    # Reject binary float on the wire, duplicate positions/stops, bad stops, and naive datetimes.
    with pytest.raises(ValidationError, match="got float"):
        AccountSnapshot.model_validate(
            {"as_of": "2026-12-01", "cash": 100.5, "equity_high_water_mark": "1000"}
        )
    with pytest.raises(ValidationError, match="duplicate position"):
        AccountSnapshot(
            as_of=date(2026, 12, 1),
            cash=Decimal(100),
            equity_high_water_mark=Decimal(1000),
            positions=(pos, pos),
        )
    with pytest.raises(ValidationError, match="initial_stop must be below"):
        PositionRecord(
            symbol=parse_symbol("NVDA"),
            sector="tech",
            quantity=1,
            entry_price=Decimal(100),
            entry_session=date(2026, 12, 1),
            initial_stop=Decimal(100),
            current_stop=Decimal(100),
            sessions_held=0,
            highest_close=Decimal(100),
        )
    with pytest.raises(ValidationError, match="protective_stop must be below"):
        OrderIntent(
            intent_id="id-1",
            run_id="r-1",
            session=date(2026, 12, 1),
            created_at=t0,
            valid_until=t1,
            symbol=parse_symbol("AAPL"),
            side=Side.BUY,
            quantity=1,
            order_type=OrderType.MARKET,
            reference_price=Decimal(100),
            protective_stop=Decimal(105),
            reason=IntentReason.ENTRY,
            rationale="bad stop",
            strategy="s",
        )
    with pytest.raises(ValidationError, match="duplicate target_stops"):
        DecisionResponse(
            run_id="r-1",
            session_as_of=date(2026, 12, 1),
            created_at=t0,
            valid_until=t1,
            profile_name="core70-wise",
            profile_version="0.2.0",
            profile_fingerprint=fp,
            snapshot_id="snap-1",
            data_quality_grade=QualityGrade.PROTOTYPE,
            regime_bullish=True,
            equity=Decimal(1000),
            cash=Decimal(500),
            next_equity_high_water_mark=Decimal(1000),
            breaker_active=False,
            rerisk_step=0,
            exposure_cap=Decimal("0.70"),
            target_stops=(stop_sync, stop_sync),
        )


def test_cli_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == __version__

    assert main(["config", "validate", str(PAPER_CFG)]) == 0
    val_out = capsys.readouterr().out
    assert "paper-mac 0.1.0" in val_out

    assert main(["config", "show", str(PAPER_CFG)]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["fingerprint"] == fingerprint(load_config(PAPER_CFG))

    assert main(["config", "fingerprint", str(PAPER_CFG)]) == 0
    assert capsys.readouterr().out.strip() == doc["fingerprint"]

    missing = str(tmp_path / "missing.toml")
    assert main(["config", "validate", str(PAPER_CFG), missing]) == 1
    capsys.readouterr()
    assert main(["config", "show", missing]) == 1
    capsys.readouterr()
    assert main(["config", "fingerprint", missing]) == 1
    capsys.readouterr()
