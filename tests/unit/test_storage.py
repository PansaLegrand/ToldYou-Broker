"""Phase 1 tests: SQLite WAL state store, pre-send idempotency, JSONL audit, and status CLI."""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from toldyou_broker.cli import main
from toldyou_broker.core import Side, parse_symbol
from toldyou_broker.storage import (
    AuditLogger,
    DuplicateIntentError,
    OrderStatus,
    OrderStyle,
    StateStore,
    StopStatus,
    StorageError,
    StoredFill,
    StoredOrder,
    StoredPositionMeta,
    StoredProtectiveStop,
    StoredRun,
    resolve_broker_dir,
)


def test_resolve_broker_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_broker_dir(tmp_path) == tmp_path.resolve()
    monkeypatch.setenv("TOLDYOU_BROKER_DIR", str(tmp_path / "from_env"))
    assert resolve_broker_dir() == (tmp_path / "from_env").resolve()
    monkeypatch.delenv("TOLDYOU_BROKER_DIR", raising=False)
    assert resolve_broker_dir().name == ".toldyou-broker"


def test_state_store_orders_stops_fills_positions_and_kill_switch(tmp_path: Path) -> None:
    bdir = tmp_path / "broker"
    store = StateStore(bdir)
    assert store.db_path.exists()
    assert store.has_kill_switch_file() is False
    (bdir / "KILL_SWITCH").write_text("halt\n", encoding="utf-8")
    assert store.has_kill_switch_file() is True

    t0 = datetime(2026, 12, 1, 21, 25, tzinfo=UTC)

    # 1. Account state init & kill switch transitions.
    with pytest.raises(StorageError, match="initialized"):
        store.set_kill_switch(1, "early", t0)

    acct = store.init_or_get_account_state(Decimal("100000.00"), t0)
    assert acct.equity_high_water_mark == Decimal("100000.00")
    assert store.init_or_get_account_state(Decimal("50000.00"), t0) == acct

    halted = store.set_kill_switch(2, "daily loss", t0 + timedelta(minutes=1))
    assert halted.kill_switch_tier == 2
    assert halted.kill_switch_reason == "daily loss"

    # 2. Run & pre-send order reservation + duplicate prevention + FK guard.
    assert store.get_run("missing") is None
    run = StoredRun(
        run_id="live-core70-wise-2026-12-01",
        session_as_of=date(2026, 12, 1),
        profile_name="core70-wise",
        profile_fingerprint="sha256:" + "a" * 64,
        snapshot_id="snap-1",
        decision_json="{}",
        gate_passed=True,
        created_at=t0,
    )
    store.record_run(run)
    store.record_run(run.model_copy(update={"gate_passed": False}))
    loaded_run = store.get_run(run.run_id)
    assert loaded_run is not None
    assert loaded_run.gate_passed is False

    ord_aapl = StoredOrder(
        intent_id="live-core70-wise-2026-12-01-AAPL-001",
        run_id=run.run_id,
        symbol=parse_symbol("AAPL"),
        side=Side.BUY,
        order_style=OrderStyle.OPG_LMT,
        requested_qty=38,
        limit_price=Decimal("233.31"),
        created_at=t0,
        updated_at=t0,
    )
    store.reserve_order(ord_aapl)

    # Second identical intent_id MUST raise DuplicateIntentError!
    with pytest.raises(DuplicateIntentError, match="already journaled"):
        store.reserve_order(ord_aapl)

    # Foreign-key violation on unknown run_id raises StorageError.
    with pytest.raises(StorageError, match="failed to reserve"):
        store.reserve_order(
            ord_aapl.model_copy(update={"intent_id": "other-id", "run_id": "unknown-run"})
        )

    with pytest.raises(StorageError, match="unknown intent_id"):
        store.update_order("missing-id", OrderStatus.SUBMITTED, t0)

    assert len(store.list_orders(run_id=run.run_id, active_only=True)) == 1
    filled_ord = store.update_order(
        ord_aapl.intent_id,
        status=OrderStatus.FILLED,
        updated_at=t0 + timedelta(hours=12),
        filled_qty=38,
        ib_order_id=101,
        ib_perm_id=9001,
        avg_fill_price=Decimal("230.10"),
    )
    assert filled_ord.status is OrderStatus.FILLED
    assert filled_ord.avg_fill_price == Decimal("230.10")
    assert store.list_orders(active_only=True) == []

    # 3. Protective stops CRUD.
    stop = StoredProtectiveStop(
        symbol=parse_symbol("AAPL"),
        order_ref="gtc-stop:AAPL",
        ib_order_id=102,
        covered_qty=38,
        stop_price=Decimal("212.80"),
        status=StopStatus.ACTIVE_AT_IB,
        updated_at=t0,
    )
    store.upsert_protective_stop(stop)
    store.upsert_protective_stop(stop.model_copy(update={"stop_price": Decimal("218.00")}))
    got_stop = store.get_protective_stop(parse_symbol("AAPL"))
    assert got_stop is not None
    assert got_stop.stop_price == Decimal("218.00")
    assert len(store.list_protective_stops(active_only=True)) == 1
    store.delete_protective_stop(parse_symbol("AAPL"))
    assert store.get_protective_stop(parse_symbol("AAPL")) is None

    # 4. Execution fill deduplication (replay idempotency).
    fill = StoredFill(
        exec_id="0001.20261202.01",
        order_ref=ord_aapl.intent_id,
        symbol=parse_symbol("AAPL"),
        side=Side.BUY,
        shares=38,
        price=Decimal("230.10"),
        commission=Decimal("1.00"),
        executed_at=t0 + timedelta(hours=12),
    )
    assert store.record_fill(fill) is True
    assert store.record_fill(fill) is False
    assert len(store.list_fills(parse_symbol("AAPL"))) == 1
    assert len(store.list_fills()) == 1

    # 5. Positions metadata CRUD.
    meta = StoredPositionMeta(
        symbol=parse_symbol("AAPL"),
        sector="technology",
        quantity=38,
        entry_price=Decimal("230.10"),
        entry_session=date(2026, 12, 2),
        initial_stop=Decimal("212.80"),
        current_stop=Decimal("212.80"),
        stage="entered",
        sessions_held=0,
        highest_close=Decimal("230.10"),
        updated_at=t0,
    )
    store.upsert_position_meta(meta)
    store.upsert_position_meta(meta.model_copy(update={"sessions_held": 3, "stage": "scaled_out"}))
    got_meta = store.get_position_meta(parse_symbol("AAPL"))
    assert got_meta is not None
    assert got_meta.sessions_held == 3
    assert len(store.list_positions_meta()) == 1

    # 6. AuditLogger + CLI `status` and `audit tail`.
    audit = AuditLogger(bdir)
    assert audit.tail(limit=5) == []
    assert audit.tail(limit=0) == []
    ev1 = audit.append("CYCLE_STARTED", {"ok": True}, run_id=run.run_id, now_utc=t0)
    ev2 = audit.append(
        "ORDER_FILLED",
        {"shares": 38},
        run_id=run.run_id,
        symbol="AAPL",
        intent_id=ord_aapl.intent_id,
        now_utc=t0 + timedelta(seconds=5),
    )
    assert ev1.seq == 1
    assert ev2.seq == 2
    assert len(audit.tail(limit=1)) == 1
    assert len(audit.tail(limit=10, day=date(2026, 12, 1))) == 2
    assert audit.tail(limit=10, day=date(2026, 12, 5)) == []

    assert main(["status", "--data-dir", str(bdir)]) == 0

    store.delete_position_meta(parse_symbol("AAPL"))
    assert store.get_position_meta(parse_symbol("AAPL")) is None


def test_status_and_audit_cli_output_and_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bdir = tmp_path / "cli_state"
    AuditLogger(bdir).append(
        "TEST_EVENT", {"k": "v"}, now_utc=datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    )

    assert main(["status", "--data-dir", str(bdir)]) == 0
    st_doc = json.loads(capsys.readouterr().out)
    assert st_doc["tracked_positions_count"] == 0

    assert main(["audit", "tail", "--limit", "5", "--data-dir", str(bdir)]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    assert "TEST_EVENT" in lines[0]

    assert main(["audit", "tail", "--date", "not-a-date", "--data-dir", str(bdir)]) == 1
    assert "FAIL" in capsys.readouterr().err
