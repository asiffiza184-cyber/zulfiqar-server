from pathlib import Path
import json

ROOT = Path(__file__).resolve().parents[2]

def test_server_contract_handshake_and_sync_routes_match_v3_schema():
    main = (ROOT / "backend/app/main.py").read_text(encoding="utf-8")
    schemas = (ROOT / "backend/app/schemas.py").read_text(encoding="utf-8")
    contract = json.loads((ROOT / "backend/contracts/data-contract-v3.schema.json").read_text(encoding="utf-8"))
    assert contract["contractVersion"] == 3
    assert "scoringVersion" in contract["$defs"]["recordPayload"]["properties"]
    assert "eliminationNumber" in contract["$defs"]["match_statPayload"]["properties"]
    assert "scoringVersion" in contract["$defs"]["match_statPayload"]["properties"]
    assert "DATA_CONTRACT_VERSION = 3" in schemas
    assert '@app.get("/v1/contract")' in main
    assert '"dataContractVersion": DATA_CONTRACT_VERSION' in main
    assert '"contractVersion": DATA_CONTRACT_VERSION' in main
    assert 'contractVersion: int = Query(..., ge=1)' in main
    assert set(contract["supportedEntities"]) == {"player", "record", "match_stat", "slot_history", "scoring_rule"}
