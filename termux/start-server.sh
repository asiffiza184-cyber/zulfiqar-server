#!/data/data/com.termux/files/usr/bin/bash
# ZULFIQAR E SPORTS personal server. Phase 1 binds to same-device loopback only.
set -euo pipefail
umask 077
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BACKEND="$ROOT/backend"
cd "$BACKEND"

if ! command -v pkg >/dev/null 2>&1; then
  echo "This launcher must run inside Termux." >&2
  exit 1
fi
if ! command -v python >/dev/null 2>&1; then
  echo "Python missing. Termux mein: pkg install python" >&2
  exit 1
fi

# TUR is a community-maintained Termux repository, separate from the official core repo.
# It publishes prebuilt Android Python wheels, including pydantic-core for Python 3.14.
if ! dpkg -s tur-repo >/dev/null 2>&1; then
  pkg install tur-repo -y
fi

PY_MINOR="$(python -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
if [ "$PY_MINOR" != "3.14" ]; then
  echo "This Termux dependency set is pinned for Python 3.14 (found $PY_MINOR)." >&2
  echo "Update Termux packages first, then run this script again." >&2
  exit 2
fi

if [ ! -d .venv ]; then
  python -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install --only-binary=pydantic-core --extra-index-url https://termux-user-repository.github.io/pypi/ -r requirements-termux.txt
python -m pip check
python - <<'PY'
import pydantic, pydantic_core, aiosqlite
assert pydantic.__version__ == "2.14.4", pydantic.__version__
assert pydantic_core.__version__ == "2.50.5", pydantic_core.__version__
print(f"Dependencies ready: Pydantic {pydantic.__version__}, pydantic-core {pydantic_core.__version__}, aiosqlite {aiosqlite.__version__}")
PY

mkdir -p data
chmod 700 data
# Never source .env as shell code. The helper parses it and emits safely quoted exports.
eval "$(python "$ROOT/termux/prepare_server.py" --env-file "$BACKEND/.env" --data-dir "$BACKEND/data" --shell)"
chmod 600 "$BACKEND/.env"

# A historical fixed Owner account must be rotated locally before the gateway starts.
python -m app.owner_recovery --check || {
  echo "Server startup blocked: legacy fixed Owner account detected." >&2
  echo "Run: python -m app.owner_recovery --reset-legacy-owner" >&2
  exit 3
}

ADMIN_COUNT="$(python - <<'PYCOUNT'
import asyncio, os
from app.security import SecurityStore
from app.settings import Settings
async def main():
    store = SecurityStore(Settings().security_database_path)
    await store.initialize()
    print(await store.admin_count())
asyncio.run(main())
PYCOUNT
)"
if [ "$ADMIN_COUNT" = "0" ]; then
  python -m app.owner_setup
  unset ZULFIQAR_SETUP_TOKEN
fi

export SERVER_HOST="${SERVER_HOST:-127.0.0.1}"
export PORT="${PORT:-8080}"
export REQUIRE_HTTPS="${REQUIRE_HTTPS:-false}"
export ALLOW_INSECURE_LOOPBACK="${ALLOW_INSECURE_LOOPBACK:-true}"
if [ "$SERVER_HOST" != "127.0.0.1" ] && [ "$SERVER_HOST" != "localhost" ] && [ "$SERVER_HOST" != "::1" ]; then
  echo "Phase 1 permits loopback binding only. LAN/public access remains disabled." >&2
  exit 4
fi

echo "Starting ZULFIQAR E SPORTS personal server on loopback port ${PORT}."
echo "Same-device URL: http://127.0.0.1:${PORT}"
echo "The server is not exposed to other devices or the public internet in this phase."
exec python run.py
