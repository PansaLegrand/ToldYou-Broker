"""Cross-repo golden contract suite verifying ToldYou-Brain v0.2 schemas and payloads."""

import json
from pathlib import Path

from pydantic import BaseModel

from toldyou_broker.contracts import (
    AccountSnapshot,
    DecisionResponse,
    HealthResponse,
    OrderIntent,
    PositionRecord,
    StopSyncInstruction,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "contracts_v02"


def test_brain_exported_schemas_match_broker_contract_properties() -> None:
    manifest = json.loads((FIXTURES / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == "0.2"

    pairs: list[tuple[str, type[BaseModel]]] = [
        ("OrderIntent.schema.json", OrderIntent),
        ("StopSyncInstruction.schema.json", StopSyncInstruction),
        ("PositionRecord.schema.json", PositionRecord),
        ("AccountSnapshot.schema.json", AccountSnapshot),
        ("DecisionResponse.schema.json", DecisionResponse),
        ("HealthResponse.schema.json", HealthResponse),
    ]
    for filename, broker_cls in pairs:
        brain_schema = json.loads((FIXTURES / filename).read_text(encoding="utf-8"))
        broker_schema = broker_cls.model_json_schema(mode="serialization")
        assert set(brain_schema["properties"].keys()) == set(broker_schema["properties"].keys()), (
            f"property drift in {filename}"
        )


def test_real_brain_api_v02_payloads_validate_in_broker() -> None:
    health_raw = (FIXTURES / "sample_health.json").read_text(encoding="utf-8")
    acct_raw = (FIXTURES / "sample_account.json").read_text(encoding="utf-8")
    dec_raw = (FIXTURES / "sample_decision.json").read_text(encoding="utf-8")

    health = HealthResponse.model_validate_json(health_raw)
    assert health.status == "ok"
    assert health.profile_name == "core70-wise"

    acct = AccountSnapshot.model_validate_json(acct_raw)
    assert AccountSnapshot.model_validate_json(acct.model_dump_json()) == acct

    dec = DecisionResponse.model_validate_json(dec_raw)
    assert dec.schema_version == "0.2"
    assert len(dec.intents) == 7
    assert len(dec.target_stops) == 7
    assert all(i.reference_price is not None for i in dec.intents)
    assert DecisionResponse.model_validate_json(dec.model_dump_json()) == dec
