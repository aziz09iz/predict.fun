"""Unit test konfigurasi YAML + .env."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btc_updown.config import Config, load_config, update_strategy_enabled, update_yaml_scalar

SAMPLE = """
paper:
  start_balance: 500
  stake: 7.5
  db_path: data/test.db

# hanya strategi fokus
strategies:
  - name: BB20x2 60c
    mode: breakout
    period: 20
    mult: 2.0
    max_price: 0.60
  - name: RSI5 mom 60c
    mode: rsi-momentum
    period: 5
    max_price: 0.60
    low: 25
    high: 75
    rsi_period: 5

trading:
  entry_cutoff_seconds: 20

notifications:
  level: trades
  skip_alerts: off
  daily_summary: false
  daily_summary_hour: 3
"""


class TestConfigYaml(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.yaml"
        self.path.write_text(SAMPLE)

    def tearDown(self):
        self.tmp.cleanup()

    def test_load_fields(self):
        env = Path(self.tmp.name) / "missing.env"
        with mock.patch.dict(os.environ, {}, clear=False):
            cfg = load_config(self.path, env)
        self.assertEqual(cfg.start_balance, 500.0)
        self.assertEqual(cfg.stake, 7.5)
        self.assertEqual(cfg.db_path, "data/test.db")
        self.assertEqual(cfg.entry_cutoff_seconds, 20)
        self.assertEqual(cfg.notify_level, "trades")
        self.assertEqual(cfg.skip_alerts, "off")
        self.assertFalse(cfg.daily_summary)
        self.assertEqual(cfg.daily_summary_hour, 3)
        self.assertEqual(len(cfg.strategy_specs), 2)
        self.assertEqual(cfg.strategy_specs[1].rsi_period, 5)
        self.assertEqual(cfg.strategy_specs[1].low, 25.0)

    def test_secrets_come_from_env_not_yaml(self):
        env = Path(self.tmp.name) / ".env"
        env.write_text("TELEGRAM_BOT_TOKEN=abc\nTELEGRAM_CHAT_ID=123\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            cfg = load_config(self.path, env)
            self.assertEqual(cfg.telegram_bot_token, "abc")
            self.assertEqual(cfg.telegram_chat_id, "123")
        # token tidak hilang dari config.yaml karena tidak pernah ditulis ke sana
        self.assertNotIn("TELEGRAM_BOT_TOKEN", self.path.read_text())

    def test_update_scalar_preserves_comments(self):
        update_yaml_scalar(self.path, "runtime.poll_seconds", 2.5)
        text = self.path.read_text()
        self.assertIn("# hanya strategi fokus", text)
        self.assertIn("poll_seconds: 2.5", text)
        cfg = load_config(self.path, Path(self.tmp.name) / "missing.env")
        self.assertEqual(cfg.poll_seconds, 2.5)

    def test_update_existing_scalar_in_place(self):
        update_yaml_scalar(self.path, "paper.stake", 12.0)
        text = self.path.read_text()
        self.assertEqual(text.count("stake:"), 1)
        self.assertIn("stake: 12.0", text)
        self.assertIn("# hanya strategi fokus", text)

    def test_update_quotes_strings(self):
        update_yaml_scalar(self.path, "notifications.level", "off")
        self.assertIn("level: 'off'", self.path.read_text())
        cfg = load_config(self.path, Path(self.tmp.name) / "missing.env")
        self.assertEqual(cfg.notify_level, "off")

    def test_update_strategy_enabled_inserts_and_updates(self):
        update_strategy_enabled(self.path, "RSI5 mom 60c", False)
        text = self.path.read_text()
        self.assertIn("enabled: false", text)
        self.assertIn("# hanya strategi fokus", text)
        cfg = load_config(self.path, Path(self.tmp.name) / "missing.env")
        by_name = {s.name: s for s in cfg.strategy_specs}
        self.assertFalse(by_name["RSI5 mom 60c"].enabled)
        self.assertTrue(by_name["BB20x2 60c"].enabled)

        update_strategy_enabled(self.path, "RSI5 mom 60c", True)
        self.assertEqual(self.path.read_text().count("enabled: true"), 1)
        cfg = load_config(self.path, Path(self.tmp.name) / "missing.env")
        self.assertTrue({s.name: s for s in cfg.strategy_specs}["RSI5 mom 60c"].enabled)

    def test_update_strategy_enabled_unknown(self):
        with self.assertRaises(ValueError):
            update_strategy_enabled(self.path, "tidak-ada", False)

    def test_missing_file_uses_defaults(self):
        cfg = load_config(Path(self.tmp.name) / "none.yaml", Path(self.tmp.name) / "missing.env")
        self.assertEqual(cfg.stake, 10.0)
        self.assertIsInstance(cfg, Config)


if __name__ == "__main__":
    unittest.main()
