"""Tests for production security configuration and its audit command."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app_factory import create_app
from security_audit import audit_security_settings


class SecurityAuditTest(unittest.TestCase):
    def test_development_defaults_keep_local_cookie_policy(self):
        report = audit_security_settings({"DUNGEON_ENV": "development"})

        self.assertTrue(report["ok"], report)
        self.assertFalse(report["checks"]["session_cookie_secure"])
        self.assertTrue(report["checks"]["session_cookie_httponly"])
        self.assertEqual(report["checks"]["session_cookie_samesite"], "Lax")

    def test_production_rejects_missing_secret_and_enabled_debug(self):
        report = audit_security_settings({
            "DUNGEON_ENV": "production",
            "DUNGEON_SECRET_KEY": "do-not-print-this-placeholder",
            "FLASK_DEBUG": "true",
        })

        self.assertFalse(report["ok"])
        self.assertEqual(
            {issue["code"] for issue in report["issues"]},
            {"PRODUCTION_SECRET_REQUIRED", "PRODUCTION_DEBUG_ENABLED"},
        )
        self.assertNotIn("do-not-print-this-placeholder", json.dumps(report))

    def test_production_secret_is_accepted_without_exposing_it(self):
        secret = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"
        report = audit_security_settings({
            "DUNGEON_ENV": "production",
            "DUNGEON_SECRET_KEY": secret,
        })

        self.assertTrue(report["ok"], report)
        self.assertTrue(report["checks"]["session_cookie_secure"])
        self.assertNotIn(secret, json.dumps(report))

    def test_invalid_environment_and_weak_or_whitespace_secret_are_rejected(self):
        for environment, secret in (
            ("staging", "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"),
            ("production", "short"),
            ("production", "a1b2c3d4 e5f6a7b8c9d0e1f2a3b4c5d6"),
            ("production", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"),
        ):
            with self.subTest(environment=environment, secret_length=len(secret)):
                report = audit_security_settings({
                    "DUNGEON_ENV": environment,
                    "DUNGEON_SECRET_KEY": secret,
                })
                self.assertFalse(report["ok"])

    def test_production_application_refuses_unsafe_configuration(self):
        with patch.dict(os.environ, {
            "DUNGEON_ENV": "production",
            "DUNGEON_SECRET_KEY": "too-short",
            "DUNGEON_DB_PATH": str(Path(tempfile.gettempdir()) / "must-not-be-created.sqlite3"),
            "FLASK_DEBUG": "",
        }):
            with self.assertRaisesRegex(RuntimeError, "PRODUCTION_SECRET_REQUIRED"):
                create_app()

    def test_production_app_uses_secure_session_cookie(self):
        secret = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "DUNGEON_ENV": "production",
            "DUNGEON_SECRET_KEY": secret,
            "DUNGEON_DB_PATH": str(Path(directory) / "production-test.sqlite3"),
            "FLASK_DEBUG": "",
        }):
            app = create_app()
            self.assertFalse(app.config["DEBUG"])
            self.assertTrue(app.config["SESSION_COOKIE_SECURE"])
            self.assertTrue(app.config["SESSION_COOKIE_HTTPONLY"])
            self.assertEqual(app.config["SESSION_COOKIE_SAMESITE"], "Lax")

            response = app.test_client().post(
                "/api/v1/auth/register",
                json={"username": "security_user", "password": "test-pass"},
            )
            self.assertEqual(response.status_code, 201, response.json)
            cookie = response.headers["Set-Cookie"]
            self.assertIn("Secure", cookie)
            self.assertIn("HttpOnly", cookie)
            self.assertIn("SameSite=Lax", cookie)

    def test_cli_audits_environment_without_printing_secret(self):
        project_root = Path(__file__).resolve().parents[1]
        secret = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"
        environment = os.environ.copy()
        environment.update(DUNGEON_ENV="production", DUNGEON_SECRET_KEY=secret, FLASK_DEBUG="")
        process = subprocess.run(
            [sys.executable, str(project_root / "security_audit.py")],
            cwd=project_root,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        self.assertTrue(json.loads(process.stdout)["ok"])
        self.assertNotIn(secret, process.stdout)

    def test_cli_returns_failure_and_does_not_echo_invalid_secret(self):
        project_root = Path(__file__).resolve().parents[1]
        secret = "too-short-sensitive-value"
        environment = os.environ.copy()
        environment.update(DUNGEON_ENV="production", DUNGEON_SECRET_KEY=secret, FLASK_DEBUG="")
        process = subprocess.run(
            [sys.executable, str(project_root / "security_audit.py")],
            cwd=project_root,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(process.returncode, 1)
        report = json.loads(process.stdout)
        self.assertFalse(report["ok"])
        self.assertIn("PRODUCTION_SECRET_REQUIRED", {issue["code"] for issue in report["issues"]})
        self.assertNotIn(secret, process.stdout)


if __name__ == "__main__":
    unittest.main()
