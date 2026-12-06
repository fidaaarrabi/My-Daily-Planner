import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import planner


class FakeVault:
    def __init__(self):
        self.values = {}

    def get_password(self, service, provider):
        return self.values.get((service, provider))

    def set_password(self, service, provider, key):
        self.values[service, provider] = key


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.config = root / "config.json"
        self.vault = FakeVault()
        for name, value in (
            ("DATA_DIR", str(root)),
            ("CONFIG_PATH", str(self.config)),
            ("PLAN_PATH", str(root / "plan.json")),
            ("credential_backend", lambda: self.vault),
        ):
            mock = patch.object(planner, name, value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_migrate_both_providers(self):
        old = {"keys": {"gemini": "fake-g", "anthropic": "fake-a"}, "profile": "rules"}
        self.config.write_text(json.dumps(old))
        app = planner.AppState()
        self.assertEqual(app.saved_key("gemini"), "fake-g")
        self.assertEqual(app.saved_key("anthropic"), "fake-a")
        self.assertEqual(json.loads(self.config.read_text()), {"profile": "rules"})

    def test_migration_failure_preserves_file(self):
        old = {"keys": {"gemini": "fake-g", "anthropic": "fake-a"}}
        self.config.write_text(json.dumps(old))
        with patch.object(self.vault, "set_password", side_effect=RuntimeError):
            with self.assertRaises(planner.CredentialStorageError):
                planner.AppState()
        self.assertEqual(json.loads(self.config.read_text()), old)

    def test_conflict_preserves_file_and_vault(self):
        old = {"api_key": "old-fake"}
        self.config.write_text(json.dumps(old))
        self.vault.set_password(planner.KEYRING_SERVICE, "anthropic", "new-fake")
        with self.assertRaises(planner.CredentialStorageError):
            planner.AppState()
        self.assertEqual(json.loads(self.config.read_text()), old)
        self.assertEqual(planner.read_credential("anthropic"), "new-fake")

    def test_settings_never_persists_key_or_returns_it(self):
        app = planner.AppState()
        with patch.object(planner, "APP", app):
            response = planner.api_settings({"provider": "gemini", "api_key": "fake-g"})
            self.assertTrue(response["keys_saved"]["gemini"])
            self.assertNotIn("fake-g", json.dumps(response))
            self.assertNotIn("fake-g", self.config.read_text())
            self.assertEqual(app.api_key(), "fake-g")
            planner.api_settings({"provider": "gemini", "api_key": ""})
            self.assertEqual(app.api_key(), "fake-g")

    def test_failed_save_never_writes_plaintext(self):
        with patch.object(planner, "APP", planner.AppState()):
            with patch.object(self.vault, "set_password", side_effect=RuntimeError):
                with self.assertRaises(planner.ApiError) as caught:
                    planner.api_settings({"api_key": "fake-g"})
            self.assertEqual(caught.exception.code, 503)
            self.assertFalse(self.config.exists())

    def test_environment_fallback(self):
        app = planner.AppState()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "fake-env"}):
            self.assertEqual(app.api_key(), "fake-env")
            self.assertFalse(app.public_state()["keys_saved"]["gemini"])

    def test_verification_failure_preserves_file(self):
        old = {"keys": {"gemini": "fake-g"}}
        self.config.write_text(json.dumps(old))
        with patch.object(self.vault, "get_password", return_value=None):
            with self.assertRaises(planner.CredentialStorageError):
                planner.AppState()
        self.assertEqual(json.loads(self.config.read_text()), old)


if __name__ == "__main__":
    unittest.main()
