# Phase 4 Test Notes

- `tests/test_ledger_schema_stdlib.py` covers v2→v3 trigger migration and the existing-head UPSERT regression using Python's standard `sqlite3` module.
- `tests/test_ledger_runtime.py` and security/API tests require the declared `aiosqlite` dependency for their production runtime path.
- The preparation environment lacked `aiosqlite`. A temporary, unshipped compatibility adapter was used to exercise functional SQL and FastAPI request paths. It is synchronous and is not a substitute for native async-driver, concurrency, or deployment testing.
- `.github/workflows/server-ci.yml` installs `backend/requirements.txt` and runs the complete test suite with the real dependency.
