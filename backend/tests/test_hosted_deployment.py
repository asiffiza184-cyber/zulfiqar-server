from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from run_hosted import validate_hosted_environment


class HostedDeploymentConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = self.root / "persistent"
        self.env = {
            "REQUIRE_HTTPS": "true",
            "SECURITY_JWT_SECRET": "j" * 64,
            "ZULFIQAR_SETUP_TOKEN": "s" * 64,
            "ALLOWED_HOSTS": "zfqsrv.example.net,api.example.net",
            "TRUSTED_PROXY_IPS": "10.20.0.0/16,127.0.0.1/32",
            "PORT": "8080",
            "ZFQ_DATA_DIR": str(self.data),
        }

    def test_valid_managed_tls_profile(self):
        config = validate_hosted_environment(self.env)
        self.assertTrue(config.proxy_headers)
        self.assertEqual(config.port, 8080)
        self.assertIn("10.20.0.0/16", config.trusted_proxy_ips)
        self.assertTrue(config.data_dir.is_dir())
        self.assertEqual(config.sync_db.parent, config.data_dir)
        self.assertEqual(config.security_db.parent, config.data_dir)

    def test_wildcard_host_is_rejected(self):
        env = dict(self.env, ALLOWED_HOSTS="*")
        with self.assertRaisesRegex(ValueError, "exact hostnames"):
            validate_hosted_environment(env)

    def test_missing_trusted_proxy_is_rejected_without_direct_tls(self):
        env = dict(self.env, TRUSTED_PROXY_IPS="")
        with self.assertRaisesRegex(ValueError, "TRUSTED_PROXY_IPS"):
            validate_hosted_environment(env)

    def test_invalid_proxy_cidr_is_rejected(self):
        env = dict(self.env, TRUSTED_PROXY_IPS="10.0.0.999/24")
        with self.assertRaisesRegex(ValueError, "Invalid trusted proxy"):
            validate_hosted_environment(env)

    def test_jwt_and_setup_secrets_must_be_distinct(self):
        env = dict(self.env, ZULFIQAR_SETUP_TOKEN=self.env["SECURITY_JWT_SECRET"])
        with self.assertRaisesRegex(ValueError, "must be different"):
            validate_hosted_environment(env)

    def test_remote_http_mode_is_rejected(self):
        env = dict(self.env, REQUIRE_HTTPS="false")
        with self.assertRaisesRegex(ValueError, "REQUIRE_HTTPS"):
            validate_hosted_environment(env)

    def test_databases_must_be_separate_and_inside_volume(self):
        env = dict(self.env, ADMIN_SECURITY_DB=str(self.data / "sync_gateway.sqlite3"))
        with self.assertRaisesRegex(ValueError, "separate"):
            validate_hosted_environment(env)
        env = dict(self.env, ADMIN_SECURITY_DB=str(self.root / "outside.sqlite3"))
        with self.assertRaisesRegex(ValueError, "under ZFQ_DATA_DIR"):
            validate_hosted_environment(env)

    def test_direct_tls_can_run_without_proxy_headers(self):
        cert = self.root / "tls.crt"
        key = self.root / "tls.key"
        cert.write_text("test cert")
        key.write_text("test key")
        env = dict(self.env, TRUSTED_PROXY_IPS="", TLS_CERTFILE=str(cert), TLS_KEYFILE=str(key))
        config = validate_hosted_environment(env)
        self.assertFalse(config.proxy_headers)
        self.assertEqual(config.tls_certfile, str(cert))
        self.assertEqual(config.tls_keyfile, str(key))

    def test_direct_tls_requires_both_files(self):
        env = dict(self.env, TLS_CERTFILE="/tmp/cert.pem")
        with self.assertRaisesRegex(ValueError, "both TLS_CERTFILE"):
            validate_hosted_environment(env)

    def test_bootstrapped_owner_allows_setup_token_removal(self):
        self.data.mkdir(parents=True, exist_ok=True)
        security_db = self.data / "admin_security.sqlite3"
        with sqlite3.connect(security_db) as db:
            db.execute("CREATE TABLE admins (role TEXT, active INTEGER)")
            db.execute("INSERT INTO admins(role, active) VALUES('owner', 1)")
        env = dict(self.env, ZULFIQAR_SETUP_TOKEN="")
        config = validate_hosted_environment(env)
        self.assertTrue(config.security_db.exists())


if __name__ == "__main__":
    unittest.main()
