"""Phase 1 regression tests that need only the Python standard library."""
from __future__ import annotations

import ast
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"


def run_prepare(tmp_path: Path, env_text: str | None = None, *extra: str) -> subprocess.CompletedProcess[str]:
    env_file = tmp_path / "backend.env"
    if env_text is not None:
        env_file.write_text(env_text, encoding="utf-8")
    data_dir = tmp_path / "private-data"
    script = ROOT / "termux" / "prepare_server.py"
    return subprocess.run(
        [sys.executable, str(script), "--env-file", str(env_file), "--data-dir", str(data_dir), "--shell", *extra],
        text=True,
        capture_output=True,
        check=True,
    )


def parse_env(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        # The helper uses shell quoting; ask shlex for the exact stored value.
        import shlex
        parts = shlex.split(value, comments=False, posix=True)
        values[key] = parts[0] if parts else ""
    return values


def test_prepare_server_removes_legacy_keys_and_generates_random_secrets(tmp_path: Path):
    result = run_prepare(
        tmp_path,
        "ZULFIQAR_ADMIN_TOKEN=old-global-token\nOWNER_USERNAME=hussain\nOWNER_PASSWORD=old-fixed-secret\nSECURITY_JWT_SECRET=short\nFIREBASE_PROJECT_ID=old-project\nMONGODB_URI=mongodb://old-host/secret\nPOSTGRES_DSN=postgresql://old-host/secret\n",
    )
    env_file = tmp_path / "backend.env"
    data_dir = tmp_path / "private-data"
    values = parse_env(env_file)

    assert "ZULFIQAR_ADMIN_TOKEN" not in values
    assert "OWNER_USERNAME" not in values
    assert "OWNER_PASSWORD" not in values
    assert values["FIREBASE_PROJECT_ID"] == ""
    assert values["GOOGLE_APPLICATION_CREDENTIALS"] == ""
    assert values["MONGODB_URI"] == ""
    assert values["POSTGRES_DSN"] == ""
    assert len(values["SECURITY_JWT_SECRET"]) >= 32
    assert len(values["ZULFIQAR_SETUP_TOKEN"]) >= 32
    assert "first-time owner setup is ready" in result.stderr.lower()
    assert values["ZULFIQAR_SETUP_TOKEN"] not in result.stderr
    assert env_file.stat().st_mode & 0o777 == 0o600
    assert data_dir.stat().st_mode & 0o777 == 0o700
    assert (data_dir / ".setup-token-created").exists()


def test_setup_token_can_be_rotated_and_is_displayed_again(tmp_path: Path):
    first = run_prepare(tmp_path)
    values1 = parse_env(tmp_path / "backend.env")
    second = run_prepare(tmp_path)
    assert "FIRST-TIME OWNER SETUP IS READY" not in second.stderr
    rotated = run_prepare(tmp_path, None, "--rotate-setup-token")
    values2 = parse_env(tmp_path / "backend.env")
    assert values1["ZULFIQAR_SETUP_TOKEN"] != values2["ZULFIQAR_SETUP_TOKEN"]
    assert "FIRST-TIME OWNER SETUP IS READY" in rotated.stderr


def test_prepare_server_removes_setup_token_after_owner_exists(tmp_path: Path):
    env_file = tmp_path / "backend.env"
    data_dir = tmp_path / "private-data"
    data_dir.mkdir()
    db_path = data_dir / "admin_security.sqlite3"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE admins (admin_id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO admins(admin_id) VALUES('existing-owner')")
    result = run_prepare(
        tmp_path,
        f"ADMIN_SECURITY_DB={db_path}\nZULFIQAR_SETUP_TOKEN=previous-setup-token-with-sufficient-length\n",
    )
    values = parse_env(env_file)
    assert "ZULFIQAR_SETUP_TOKEN" not in values
    assert "FIRST-TIME OWNER SETUP IS READY" not in result.stderr
    assert not (data_dir / ".setup-token-created").exists()


def test_security_source_has_no_global_owner_token_bypass_or_default_seeder():
    security = (BACKEND / "app" / "security.py").read_text(encoding="utf-8")
    main = (BACKEND / "app" / "main.py").read_text(encoding="utf-8")
    settings = (BACKEND / "app" / "settings.py").read_text(encoding="utf-8")
    assert "ZULFIQAR_ADMIN_TOKEN" not in security
    assert "admin_token" not in settings
    assert "ensure_permanent_owner" not in main
    assert "legacy_default_owner_exists" in main
    tree = ast.parse(security)
    store = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "SecurityStore")
    method_names = [node.name for node in store.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    assert method_names.count("recover_legacy_owner") == 1


def test_first_owner_setup_reserves_the_old_fixed_username():
    security = (BACKEND / "app" / "security.py").read_text(encoding="utf-8")
    tree = ast.parse(security)
    store = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "SecurityStore")
    method = next(node for node in store.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "bootstrap_owner")
    method_source = ast.get_source_segment(security, method) or ""
    assert 'normalized == "hussain"' in method_source
    assert "legacy fixed Owner username is reserved" in method_source


def test_termux_launcher_uses_loopback_and_supported_wheel_index():
    launcher = (ROOT / "termux" / "start-server.sh").read_text(encoding="utf-8")
    requirements = (BACKEND / "requirements-termux.txt").read_text(encoding="utf-8")
    assert "127.0.0.1" in launcher
    assert "ALLOW_INSECURE_LOOPBACK" in launcher
    assert "termux-user-repository.github.io/pypi/" in launcher
    assert "Eutalix" not in launcher
    assert "pydantic==2.14.4" in requirements
    assert "pydantic_core-2.50.0" not in launcher


def test_first_owner_setup_is_local_hidden_password_prompt():
    owner_setup = (BACKEND / "app" / "owner_setup.py").read_text(encoding="utf-8")
    assert "getpass.getpass" in owner_setup
    assert "_remove_setup_token" in owner_setup
    assert "app-launch lock" in owner_setup
    assert "requests." not in owner_setup and "httpx." not in owner_setup


def test_termux_launcher_runs_owner_setup_before_starting_api():
    launcher = (ROOT / "termux" / "start-server.sh").read_text(encoding="utf-8")
    assert "python -m app.owner_setup" in launcher
    assert "unset ZULFIQAR_SETUP_TOKEN" in launcher
    assert launcher.index("python -m app.owner_setup") < launcher.index("exec python run.py")
