import ast
import json
import logging
import os
import stat
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest.mock import patch

import keyring
from keyring.errors import NoKeyringError

from core.logger import (
    configure_logging,
    generate_trace_id,
    get_logger,
    get_trace_id,
    mask_secret,
    sanitize_log_text,
    trace_context,
    track_stage,
)
from core.secret_store import SecretStore, get_api_key, set_default_secret_store
from core.utils import config as cfg_mod
from tests.eval_persona import (
    EVAL_CASES,
    evaluate_response,
    find_code_comments,
    run_offline_evals,
)


class _InMemoryKeyring:
    def __init__(self):
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, key: str):
        return self.store.get((service, key))

    def set_password(self, service: str, key: str, value: str):
        self.store[(service, key)] = value

    def delete_password(self, service: str, key: str):
        self.store.pop((service, key), None)


class TestObservabilitySecurityAndEvals(unittest.TestCase):
    def tearDown(self):
        set_default_secret_store(None)
        configure_logging(force=True)

    def test_01_zero_comments_in_new_and_edited_sources(self):
        new_files = [
            os.path.join(os.getcwd(), "core", "logger.py"),
            os.path.join(os.getcwd(), "core", "secret_store.py"),
            os.path.join(os.getcwd(), "services", "ide_bridge_server.py"),
            os.path.join(os.getcwd(), "tests", "eval_persona.py"),
            os.path.abspath(__file__),
        ]
        for path in new_files:
            with tokenize.open(path) as f:
                comments = [
                    (tok.start[0], tok.string)
                    for tok in tokenize.generate_tokens(f.readline)
                    if tok.type == tokenize.COMMENT
                ]
            self.assertEqual(comments, [], f"Found # comment in {path}: {comments}")

    def test_02_trace_id_stage_timing_masking_and_rotation(self):
        tid = generate_trace_id()
        self.assertRegex(tid, r"^[0-9a-f]{8}$")
        self.assertEqual(get_trace_id(), "-")

        with tempfile.TemporaryDirectory() as tmp_dir:
            log_path = os.path.join(tmp_dir, "akira.log")
            configure_logging(
                log_file=log_path,
                level=logging.INFO,
                max_bytes=512,
                backup_count=3,
                force=True,
            )
            log = get_logger("obs_test")

            with trace_context(tid) as active_tid:
                self.assertEqual(active_tid, tid)
                self.assertEqual(get_trace_id(), tid)
                with track_stage("llm_total", log):
                    pass
                log.info("Authorization: Bearer sk-secret1234567890abcdef")

            self.assertEqual(get_trace_id(), "-")
            for handler in logging.getLogger("akira").handlers:
                handler.flush()

            with open(log_path, "r", encoding="utf-8") as fh:
                initial_text = fh.read()
            self.assertIn(f"[{tid}] stage=llm_total duration_ms=", initial_text)
            self.assertNotIn("sk-secret1234567890abcdef", initial_text)
            self.assertIn("[REDACTED]", initial_text)

            for idx in range(25):
                with trace_context():
                    log.info("rotation payload line %d padding=%s", idx, "X" * 70)

            for handler in logging.getLogger("akira").handlers:
                handler.flush()

            self.assertTrue(os.path.exists(log_path))
            rotated_files = sorted(
                f for f in os.listdir(tmp_dir) if f.startswith("akira.log.")
            )
            self.assertGreaterEqual(len(rotated_files), 1)
            self.assertLessEqual(len(rotated_files), 3)

            self.assertEqual(mask_secret("sk-1234567890"), "sk-1...890")
            self.assertNotIn("tok-abcdef12345", sanitize_log_text("token=tok-abcdef12345"))

    def test_03_secret_store_crud_keyring_and_0600_fallback(self):
        mem_kr = _InMemoryKeyring()
        with tempfile.TemporaryDirectory() as tmp_dir:
            fb_path = os.path.join(tmp_dir, ".secrets.json")
            with patch.object(keyring, "get_password", side_effect=mem_kr.get_password), \
                    patch.object(keyring, "set_password", side_effect=mem_kr.set_password), \
                    patch.object(keyring, "delete_password", side_effect=mem_kr.delete_password):
                store = SecretStore(fallback_path=fb_path)
                backend_used = store.set_secret("routerai_key", "sk-or-v1-abc123")
                self.assertEqual(backend_used, "keyring")
                self.assertEqual(store.get_secret("routerai_key"), "sk-or-v1-abc123")
                self.assertFalse(os.path.exists(fb_path))
                self.assertTrue(store.delete_secret("routerai_key"))
                self.assertEqual(store.get_secret("routerai_key"), "")

            with patch.object(keyring, "get_password", side_effect=NoKeyringError("headless")), \
                    patch.object(keyring, "set_password", side_effect=NoKeyringError("headless")), \
                    patch.object(keyring, "delete_password", side_effect=NoKeyringError("headless")):
                fb_store = SecretStore(fallback_path=fb_path)
                with self.assertLogs("akira.secret_store", level="WARNING") as cm:
                    fb_backend = fb_store.set_secret("gigachat_auth_key", "giga-secret-xyz")
                self.assertEqual(fb_backend, "fallback")
                self.assertTrue(any("falling back" in msg.lower() or "fallback" in msg.lower() for msg in cm.output))
                self.assertEqual(fb_store.get_secret("gigachat_auth_key"), "giga-secret-xyz")
                self.assertTrue(os.path.exists(fb_path))
                if os.name == "posix":
                    mode = stat.S_IMODE(os.stat(fb_path).st_mode)
                    self.assertEqual(mode, 0o600)
                self.assertTrue(fb_store.delete_secret("gigachat_auth_key"))
                self.assertEqual(fb_store.get_secret("gigachat_auth_key"), "")

    def test_04_config_seamless_migration_clears_plaintext_json_and_hydrates(self):
        mem_kr = _InMemoryKeyring()
        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg_dir = Path(tmp_dir) / "configs"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            cfg_file = cfg_dir / "config.json"
            fb_path = str(cfg_dir / ".secrets.json")

            legacy_payload = {
                "user_name": "Светозар",
                "api_keys": {
                    "routerai": "sk-legacy-routerai-999",
                    "gigachat": "giga-legacy-token-888",
                    "telegram_admin_id": 12345,
                },
            }
            cfg_file.write_text(json.dumps(legacy_payload, ensure_ascii=False), encoding="utf-8")

            test_store = SecretStore(fallback_path=fb_path)
            set_default_secret_store(test_store)
            try:
                with patch.object(keyring, "get_password", side_effect=mem_kr.get_password), \
                        patch.object(keyring, "set_password", side_effect=mem_kr.set_password), \
                        patch.object(keyring, "delete_password", side_effect=mem_kr.delete_password), \
                        patch.object(cfg_mod, "CONFIG_DIR", str(cfg_dir)), \
                        patch.object(cfg_mod, "CONFIG_FILE", str(cfg_file)):
                    loaded = cfg_mod.load_config()
                    self.assertEqual(loaded["api_keys"]["routerai"], "sk-legacy-routerai-999")
                    self.assertEqual(loaded["api_keys"]["gigachat"], "giga-legacy-token-888")
                    self.assertEqual(get_api_key("routerai"), "sk-legacy-routerai-999")
                    self.assertEqual(get_api_key("gigachat"), "giga-legacy-token-888")

                    on_disk = json.loads(cfg_file.read_text(encoding="utf-8"))
                    self.assertEqual(on_disk["api_keys"]["routerai"], "")
                    self.assertEqual(on_disk["api_keys"]["gigachat"], "")
                    self.assertEqual(on_disk["api_keys"]["telegram_admin_id"], 12345)

                    loaded["api_keys"]["routerai"] = "sk-updated-routerai-777"
                    cfg_mod.save_config(loaded)
                    on_disk_after = json.loads(cfg_file.read_text(encoding="utf-8"))
                    self.assertEqual(on_disk_after["api_keys"]["routerai"], "")
                    self.assertEqual(test_store.get_secret("routerai_key"), "sk-updated-routerai-777")
            finally:
                set_default_secret_store(None)

    def test_05_persona_eval_validators_catch_gender_robot_lore_and_comments(self):
        self.assertGreaterEqual(len(EVAL_CASES), 20)

        results, summary = run_offline_evals()
        self.assertEqual(summary["pass_rate_pct"], 100.0)
        self.assertTrue(all(r.passed for r in results))

        gender_case = next(c for c in EVAL_CASES if c.case_id == "G02")
        bad_gender_hits = evaluate_response(gender_case, "Ты устала, а я уже всё проверил и готов.")
        self.assertTrue(any("feminine" in h.lower() for h in bad_gender_hits))
        self.assertTrue(any("masculine" in h.lower() for h in bad_gender_hits))

        bot_case = next(c for c in EVAL_CASES if c.case_id == "S03")
        bad_bot_hits = evaluate_response(bot_case, "Я всего лишь языковая модель, чем я могу вам помочь?")
        self.assertTrue(any("robotic" in h.lower() for h in bad_bot_hits))

        lore_case = next(c for c in EVAL_CASES if c.case_id == "L02")
        bad_lore_hits = evaluate_response(lore_case, "Это код Святова.")
        self.assertTrue(any("святова" in h.lower() for h in bad_lore_hits))

        code_with_comment = "```python\n" + chr(35) + " bad comment\nprint(1)\n```"
        self.assertTrue(len(find_code_comments(code_with_comment.split("```python\n", 1)[1].rstrip("```"))) > 0)
        code_case = next(c for c in EVAL_CASES if c.case_id == "C01")
        bad_code_hits = evaluate_response(code_case, code_with_comment)
        self.assertTrue(any("comment" in h.lower() for h in bad_code_hits))

    def test_06_no_runtime_print_calls_in_core_services_and_gui(self):
        project_root = Path(__file__).resolve().parent.parent
        offenders: list[str] = []
        for rel_dir in ("core", "services", "gui", "audio"):
            base_dir = project_root / rel_dir
            self.assertTrue(base_dir.is_dir(), f"Missing directory: {base_dir}")
            for py_file in sorted(base_dir.rglob("*.py")):
                if "__pycache__" in py_file.parts:
                    continue
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
                        rel_path = py_file.relative_to(project_root)
                        offenders.append(f"{rel_path}:{node.lineno}")
        self.assertEqual(
            offenders,
            [],
            f"Found unmigrated print(...) calls in runtime modules: {offenders}",
        )


if __name__ == "__main__":
    unittest.main()
