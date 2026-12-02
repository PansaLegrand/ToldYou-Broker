"""Phase 2a tests: ToldYou-Brain HTTP client, error mapping, and timeout recovery."""

from datetime import date
from pathlib import Path

import httpx
import pytest

from toldyou_broker.brain_client import (
    BrainAuthError,
    BrainClient,
    BrainConflictError,
    BrainNotFoundError,
    BrainUnavailableError,
    BrainValidationError,
)
from toldyou_broker.config import load_config
from toldyou_broker.contracts import AccountSnapshot

REPO_ROOT = Path(__file__).resolve().parents[2]
CFG = load_config(REPO_ROOT / "configs" / "paper-mac.toml")
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "contracts_v02"
SAMPLE_HEALTH = (FIXTURES / "sample_health.json").read_text(encoding="utf-8")
SAMPLE_ACCT = AccountSnapshot.model_validate_json(
    (FIXTURES / "sample_account.json").read_text(encoding="utf-8")
)
SAMPLE_DECISION = (FIXTURES / "sample_decision.json").read_text(encoding="utf-8")


def test_brain_client_missing_env_key_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TOLDYOU_BRAIN_API_KEY", raising=False)
    with pytest.raises(BrainAuthError, match="unset or empty"):
        BrainClient(CFG.brain)


def test_brain_client_happy_paths_and_status_errors() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.headers.get("Authorization") != "Bearer secret-token":
            return httpx.Response(401, json={"detail": "bad token"})
        if req.url.path == "/v1/health":
            return httpx.Response(200, text=SAMPLE_HEALTH)
        if req.url.path == "/v1/ingest":
            return httpx.Response(200, text=SAMPLE_HEALTH)
        if req.url.path == "/v1/decisions" and req.method == "POST":
            epoch = req.headers.get("X-Idempotency-Epoch")
            if epoch == "409":
                return httpx.Response(409, json={"detail": "open orders present"})
            if epoch == "422":
                return httpx.Response(422, json={"detail": "stale snapshot"})
            return httpx.Response(200, text=SAMPLE_DECISION)
        if req.url.path == "/v1/decisions/missing":
            return httpx.Response(404, json={"detail": "not found"})
        if req.url.path.startswith("/v1/decisions/"):
            return httpx.Response(200, text=SAMPLE_DECISION)
        return httpx.Response(500, text="unexpected")

    transport = httpx.MockTransport(handler)

    bad_client = BrainClient(CFG.brain, api_key="wrong", transport=transport)
    with pytest.raises(BrainAuthError, match="401"):
        bad_client.health()

    client = BrainClient(CFG.brain, api_key="secret-token", transport=transport)
    h = client.health()
    assert h.status == "ok"

    ing = client.ingest(end_session=date(2026, 11, 30), sessions=60, alias="bench")
    assert ing.is_snapshot_fresh is True

    dec = client.request_decision(SAMPLE_ACCT)
    assert len(dec.intents) == 7

    looked_up = client.get_decision(dec.run_id)
    assert looked_up == dec

    with pytest.raises(BrainNotFoundError, match="404"):
        client.get_decision("missing")
    with pytest.raises(BrainConflictError, match="409"):
        client.request_decision(SAMPLE_ACCT, idempotency_epoch=409)
    with pytest.raises(BrainValidationError, match="422"):
        client.request_decision(SAMPLE_ACCT, idempotency_epoch=422)


def test_brain_client_timeout_and_5xx_idempotent_lookup_recovery() -> None:
    calls: list[str] = []

    def recovering_handler(req: httpx.Request) -> httpx.Response:
        calls.append(f"{req.method} {req.url.path}")
        if req.method == "POST" and req.url.path == "/v1/decisions":
            raise httpx.ReadTimeout("timed out waiting for response")
        if req.method == "GET" and req.url.path == "/v1/decisions/live-core70-wise-2026-11-30":
            return httpx.Response(200, text=SAMPLE_DECISION)
        return httpx.Response(404, json={"detail": "not found"})

    client = BrainClient(
        CFG.brain, api_key="secret-token", transport=httpx.MockTransport(recovering_handler)
    )
    recovered = client.request_decision(SAMPLE_ACCT)
    assert recovered.schema_version == "0.2"
    assert calls == ["POST /v1/decisions", "GET /v1/decisions/live-core70-wise-2026-11-30"]

    # When recovery also fails to find a persisted decision -> BrainUnavailableError!
    def always_down_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            return httpx.Response(503, text="brain busy")
        return httpx.Response(404, json={"detail": "never persisted"})

    dead_client = BrainClient(
        CFG.brain,
        api_key="secret-token",
        transport=httpx.MockTransport(always_down_handler),
        max_recovery_attempts=2,
    )
    with pytest.raises(BrainUnavailableError, match="did not find a persisted decision"):
        dead_client.request_decision(SAMPLE_ACCT)


def test_brain_client_rejects_corrupt_wire_json() -> None:
    bad_wire = httpx.MockTransport(lambda _: httpx.Response(200, text='{"bad": true}'))
    client = BrainClient(CFG.brain, api_key="secret-token", transport=bad_wire)
    with pytest.raises(BrainValidationError, match="HealthResponse"):
        client.health()
    with pytest.raises(BrainValidationError, match="HealthResponse"):
        client.ingest()
    with pytest.raises(BrainValidationError, match="DecisionResponse"):
        client.get_decision("r1")
    with pytest.raises(BrainValidationError, match="DecisionResponse"):
        client.request_decision(SAMPLE_ACCT)
