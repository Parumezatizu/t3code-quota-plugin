#!/usr/bin/env python3
"""Unit tests for t3code-quota-plugin (collector.py & uninstall.sh)."""

from __future__ import annotations

import json
import os
import pathlib
import sqlite3
import subprocess
import tempfile
import unittest
from unittest import mock

import collector

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _init_mock_state_db(db_path: pathlib.Path, with_wal: bool = False) -> None:
    conn = sqlite3.connect(db_path)
    if with_wal:
        conn.execute("PRAGMA journal_mode=WAL;")
    conn.executescript(
        """
        CREATE TABLE orchestration_v2_projection_runs (
            thread_id TEXT,
            ordinal INTEGER,
            provider_instance_id TEXT,
            status TEXT,
            requested_at TEXT,
            completed_at TEXT,
            payload_json TEXT
        );
        CREATE TABLE orchestration_v2_projection_provider_turns (
            thread_id TEXT,
            provider_turn_id TEXT,
            ordinal INTEGER,
            status TEXT,
            started_at TEXT,
            completed_at TEXT,
            payload_json TEXT
        );
        CREATE TABLE orchestration_v2_projection_turn_items (
            provider_turn_id TEXT,
            type TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?,?,?)",
        (
            "t-1",
            1,
            "codex",
            "completed",
            "2026-12-22T01:00:00Z",
            "2026-12-22T01:00:10Z",
            json.dumps({"modelSelection": {"model": "gpt-5-codex"}}),
        ),
    )
    conn.execute(
        "INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,?,?,?)",
        (
            "t-1",
            2,
            "codex",
            "running",
            "2026-12-22T02:00:00Z",
            None,
            json.dumps({"modelSelection": {"model": "gpt-5-codex"}}),
        ),
    )
    conn.execute(
        "INSERT INTO orchestration_v2_projection_provider_turns VALUES (?,?,?,?,?,?,?)",
        (
            "t-1",
            "pt-1",
            1,
            "completed",
            "2026-12-22T01:00:00Z",
            "2026-12-22T01:00:04Z",
            json.dumps(
                {
                    "model": "gpt-5-codex",
                    "turnTokenUsage": {
                        "inputTokens": 4000,
                        "cachedInputTokens": 2000,
                        "outputTokens": 200,
                    },
                }
            ),
        ),
    )
    conn.execute(
        "INSERT INTO orchestration_v2_projection_provider_turns VALUES (?,?,?,?,?,?,?)",
        (
            "t-1",
            "pt-2",
            2,
            "completed",
            "2026-12-22T02:00:00Z",
            "2026-12-22T02:00:02Z",
            json.dumps(
                {
                    "model": "gpt-5-codex",
                    "turnTokenUsage": {
                        "inputTokens": 8000,
                        "cachedInputTokens": 6000,
                        "outputTokens": 100,
                    },
                }
            ),
        ),
    )
    conn.execute(
        "INSERT INTO orchestration_v2_projection_turn_items VALUES (?,?)",
        ("pt-2", "assistant_message"),
    )
    conn.execute(
        "INSERT INTO orchestration_v2_projection_turn_items VALUES (?,?)",
        ("pt-2", "command_execution"),
    )
    conn.commit()
    conn.close()


class CorsOriginTests(unittest.TestCase):
    def test_allowed_origins(self) -> None:
        allowed = [
            "http://localhost:3773",
            "https://localhost",
            "http://127.0.0.1:8080",
            "http://[::1]:3773",
            "http://10.0.0.5:3773",
            "http://172.16.1.10:3773",
            "http://192.168.1.42:3773",
            "http://100.64.0.1:3773",
            "https://100.127.255.254:8443",
        ]
        for origin in allowed:
            with self.subTest(origin=origin):
                self.assertTrue(collector._is_allowed_origin(origin))

    def test_rejected_origins(self) -> None:
        rejected = [
            None,
            "",
            "null",
            "file:///tmp/index.html",
            "ftp://127.0.0.1:21",
            "https://evil.example.com",
            "http://8.8.8.8:80",
            "http://100.63.255.255:80",
            "http://100.128.0.1:80",
            "http://192.169.1.1:80",
            "http://localhost.evil.com",
        ]
        for origin in rejected:
            with self.subTest(origin=origin):
                self.assertFalse(collector._is_allowed_origin(origin))


class RefreshCooldownTests(unittest.TestCase):
    def test_cooldown_enforces_interval(self) -> None:
        orig_last = collector._last_refresh_mono
        orig_cd = collector.REFRESH_COOLDOWN_SEC
        try:
            collector._last_refresh_mono = 0.0
            collector.REFRESH_COOLDOWN_SEC = 15.0

            ok, wait = collector._check_refresh_cooldown(100.0)
            self.assertTrue(ok)
            self.assertEqual(wait, 0.0)

            ok, wait = collector._check_refresh_cooldown(105.0)
            self.assertFalse(ok)
            self.assertAlmostEqual(wait, 10.0, places=1)

            ok, wait = collector._check_refresh_cooldown(115.0)
            self.assertTrue(ok)
            self.assertEqual(wait, 0.0)
        finally:
            collector._last_refresh_mono = orig_last
            collector.REFRESH_COOLDOWN_SEC = orig_cd


class SqliteTelemetryTests(unittest.TestCase):
    def test_consolidated_query_and_signature_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            t3_home = pathlib.Path(td)
            db_path = t3_home / "userdata" / "statev2.sqlite"
            db_path.parent.mkdir(parents=True)
            _init_mock_state_db(db_path, with_wal=False)

            orig_home = collector.T3_HOME
            orig_sig = collector._last_db_sig
            orig_cache = collector._last_threads_cache
            try:
                collector.T3_HOME = t3_home
                collector._last_db_sig = None
                collector._last_threads_cache = {}

                # First call executes single consolidated query
                res1 = collector._collect_t3_threads_telemetry(None, local_models=[])
                self.assertIn("t-1", res1)
                t1 = res1["t-1"]
                self.assertEqual(t1["turns"], 2)
                self.assertEqual(t1["total_tokens"], 8100)
                self.assertEqual(t1["ctx_used"], 4000)  # 8000 / 2 steps
                self.assertEqual(t1["cache_hit_pct"], 75.0)
                self.assertEqual(t1["decode_tps"], 50.0)  # 100 / 2.0s
                self.assertTrue(t1["is_live"])

                # Second call with unchanged db signature must skip sqlite3.connect
                with mock.patch("collector.sqlite3.connect") as m_conn:
                    res2 = collector._collect_t3_threads_telemetry(None, local_models=[])
                    m_conn.assert_not_called()
                    self.assertEqual(res2, res1)

                # Adding/modifying -wal sidecar changes signature and triggers re-query
                wal_path = db_path.with_name(db_path.name + "-wal")
                wal_path.write_bytes(b"wal-change")
                with mock.patch("collector.sqlite3.connect", wraps=sqlite3.connect) as m_conn:
                    res3 = collector._collect_t3_threads_telemetry(None, local_models=[])
                    self.assertEqual(m_conn.call_count, 1)
                    self.assertIn("t-1", res3)
            finally:
                collector.T3_HOME = orig_home
                collector._last_db_sig = orig_sig
                collector._last_threads_cache = orig_cache


class LocalModelsConfigAndBackoffTests(unittest.TestCase):
    def test_load_local_models_config_and_helpers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg_path = pathlib.Path(td) / "local-models.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "models": [
                            {
                                "id": "custom_local",
                                "label": "Custom Local 32B",
                                "match": ["custom-local", "cl32"],
                                "context": 65536,
                                "slotsUrl": "http://127.0.0.1:8080/slots",
                                "apiKeyEnv": "CUSTOM_LLM_KEY",
                                "modeLabels": {"vision": "Custom Local (Vision)"},
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"T3_LOCAL_MODELS_CONFIG": str(cfg_path)}):
                models = collector._load_local_models_config()
            self.assertEqual(len(models), 1)
            self.assertEqual(models[0]["id"], "custom_local")
            self.assertEqual(
                collector._short_model_label("local/custom-local-q4", "local", models),
                "Custom Local 32B",
            )
            self.assertEqual(collector._guess_ctx_max("custom-local-q4", models), 65536)
            self.assertIsNotNone(collector._match_local_cfg("cl32-instruct", "local", models))
            self.assertIsNone(collector._match_local_cfg("gpt-5-codex", "codex", models))

    def test_exponential_backoff_and_disabled_panel(self) -> None:
        self.assertEqual(collector._next_backoff_sec(0, base=2.0, max_sec=60.0), 0.0)
        self.assertEqual(collector._next_backoff_sec(1, base=2.0, max_sec=60.0), 2.0)
        self.assertEqual(collector._next_backoff_sec(2, base=2.0, max_sec=60.0), 4.0)
        self.assertEqual(collector._next_backoff_sec(5, base=2.0, max_sec=60.0), 32.0)
        self.assertEqual(collector._next_backoff_sec(6, base=2.0, max_sec=60.0), 60.0)
        self.assertEqual(collector._next_backoff_sec(20, base=2.0, max_sec=60.0), 60.0)

        # Disabled when URL is empty
        with mock.patch("collector.urllib.request.urlopen") as m_open:
            self.assertIsNone(collector._poll_local_panel("", []))
            m_open.assert_not_called()

        # Backoff after connection failure
        orig_fails = collector._panel_fail_count
        orig_next = collector._panel_next_try_mono
        try:
            collector._panel_fail_count = 0
            collector._panel_next_try_mono = 0.0
            with mock.patch("collector.urllib.request.urlopen", side_effect=OSError("down")) as m_open:
                self.assertIsNone(collector._poll_local_panel("http://127.0.0.1:59999/api/status", []))
                self.assertEqual(m_open.call_count, 1)
                self.assertEqual(collector._panel_fail_count, 1)
                # Immediate retry must be skipped due to backoff
                self.assertIsNone(collector._poll_local_panel("http://127.0.0.1:59999/api/status", []))
                self.assertEqual(m_open.call_count, 1)
        finally:
            collector._panel_fail_count = orig_fails
            collector._panel_next_try_mono = orig_next


class UninstallScriptTests(unittest.TestCase):
    def test_uninstall_strips_only_quota_tag_and_removes_generated_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            t3_home = pathlib.Path(td) / ".t3"
            client_dir = t3_home / "runtime" / "versions" / "0.1.15" / "client"
            client_dir.mkdir(parents=True)
            backup_dir = t3_home / "quota-plugin" / "backups"
            backup_dir.mkdir(parents=True)

            # A stale backup must NOT overwrite index.html (which now has another plugin injected).
            (backup_dir / "index.html.0.1.15.orig").write_text("<html>STALE BACKUP</html>", encoding="utf-8")

            index_html = client_dir / "index.html"
            index_html.write_text(
                "<!doctype html>\n"
                "<html>\n"
                "  <body>\n"
                '    <div id="root"></div>\n'
                '    <script defer src="/other-plugin.js" data-other="1"></script>\n'
                '    <script defer src="/t3-quota-plugin.js" data-t3-dsh-quota="1"></script>\n'
                "  </body>\n"
                "</html>\n",
                encoding="utf-8",
            )

            gen_files = [
                client_dir / "t3-quota-plugin.js",
                client_dir / "t3-quota-snapshot.json",
                client_dir / "t3-local-telemetry.json",
                client_dir / ".t3-local-telemetry.json.tmp-1234",
            ]
            for f in gen_files:
                f.write_text("{}", encoding="utf-8")

            env = os.environ.copy()
            env["T3CODE_HOME"] = str(t3_home)
            # Put a no-op systemctl ahead of PATH so host services are untouched.
            fake_bin = pathlib.Path(td) / "bin"
            fake_bin.mkdir()
            fake_systemctl = fake_bin / "systemctl"
            fake_systemctl.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            fake_systemctl.chmod(0o755)
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

            proc = subprocess.run(
                ["bash", str(REPO_ROOT / "uninstall.sh")],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

            updated = index_html.read_text(encoding="utf-8")
            self.assertNotIn('data-t3-dsh-quota="1"', updated)
            self.assertNotIn("t3-quota-plugin.js", updated)
            self.assertNotIn("STALE BACKUP", updated)
            self.assertIn('src="/other-plugin.js"', updated)
            self.assertIn('data-other="1"', updated)

            for f in gen_files:
                self.assertFalse(f.exists(), f"{f.name} should have been removed")
            self.assertTrue((t3_home / "quota-plugin" / ".client-disabled").exists())


if __name__ == "__main__":
    unittest.main()