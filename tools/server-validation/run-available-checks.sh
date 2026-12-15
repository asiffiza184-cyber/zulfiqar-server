#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT/backend"
python -m compileall -q app tests
PYTHONPATH="$ROOT/backend${PYTHONPATH:+:$PYTHONPATH}" python -m pytest -q \
  tests/test_schemas.py \
  tests/test_android_contract_parity.py \
  tests/test_database_maintenance_stdlib.py \
  tests/test_ledger_schema_stdlib.py \
  tests/test_phase1_hardening.py
