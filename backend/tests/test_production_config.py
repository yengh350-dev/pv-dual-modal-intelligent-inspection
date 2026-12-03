import unittest

from app.config import Settings


class ProductionConfigTests(unittest.TestCase):
    def test_production_rejects_short_and_development_secrets(self):
        for secret in ("short", "development-only-" + "x" * 40):
            with self.assertRaises(ValueError):
                Settings(_env_file=None, app_env="production", jwt_secret=secret)

    def test_production_rejects_wildcard_origins(self):
        with self.assertRaises(ValueError):
            Settings(_env_file=None, app_env="production", jwt_secret="a" * 40, allowed_origins=["*"])

    def test_production_valid_config_and_development_defaults(self):
        settings = Settings(_env_file=None, app_env="production", jwt_secret="x" * 40,
                            allowed_origins=["https://inspection.example.invalid"])
        self.assertEqual(settings.app_env, "production")
        self.assertEqual(Settings(_env_file=None, app_env="development").app_env, "development")
