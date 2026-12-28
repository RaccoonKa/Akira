import ast
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestPersonaProviderOpenCore(unittest.TestCase):
    def test_01_no_comments_b006_or_hardcoded_secrets(self):
        checked = [
            ROOT_DIR / "services" / "persona_provider.py",
            Path(__file__),
        ]
        todo_marker = "TO" + "DO"
        for path in checked:
            src = path.read_text(encoding="utf-8")
            tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
            comments = [t for t in tokens if t.type == tokenize.COMMENT]
            self.assertEqual(comments, [], f"Forbidden comments in {path}: {comments}")
            self.assertNotIn(todo_marker, src)
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef):
                    defaults = list(node.args.defaults) + [
                        d for d in node.args.kw_defaults if d is not None
                    ]
                    for default_node in defaults:
                        self.assertNotIsInstance(default_node, (ast.List, ast.Dict, ast.Set))

        ipv4_re = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
        sha256_re = re.compile(r"['\"][0-9a-fA-F]{64}['\"]")

        cfg_src = (ROOT_DIR / "core" / "utils" / "config.py").read_text(encoding="utf-8")
        cfg_ips = [ip for ip in ipv4_re.findall(cfg_src) if ip != "127.0.0.1"]
        self.assertEqual(cfg_ips, [], f"Hardcoded non-loopback IP in config.py: {cfg_ips}")
        self.assertIsNone(sha256_re.search(cfg_src), "Hardcoded SHA-256 literal found in config.py")

        tg_src = (ROOT_DIR / "services" / "telegram" / "telegram_bot.py").read_text(encoding="utf-8")
        tg_ips = [ip for ip in ipv4_re.findall(tg_src) if ip != "127.0.0.1"]
        self.assertEqual(tg_ips, [], f"Hardcoded non-loopback IP in telegram_bot.py: {tg_ips}")

        from core.utils import config as cfg_mod

        self.assertEqual(cfg_mod.DEFAULT_HUB_URL, "")
        self.assertEqual(cfg_mod.CREATOR_KEY_HASHES, set())

    def test_02_public_fallback_private_cache_and_remote_sync(self):
        from services.persona_provider import PersonaProvider

        with tempfile.TemporaryDirectory(prefix="akira_persona_") as tmp:
            cache_file = Path(tmp) / "private" / "persona_prompts.json"
            provider = PersonaProvider(cache_path=cache_file)

            with patch("services.persona_provider.get_hub_base_url", return_value=""):
                public_prompt = provider.build_system_prompt(
                    {"user_name": "Алекс", "user_gender": "male", "is_developer": False},
                    git_author_string="Akira <akira@example.com>",
                )
                self.assertIn("Акира", public_prompt)
                self.assertIn("Алекс", public_prompt)
                self.assertIn('--author="Akira <akira@example.com>"', public_prompt)
                self.assertNotIn("Светозар", public_prompt)

            seen_requests = []

            class _FakeResp:
                def __init__(self, status_code: int, payload: dict):
                    self.status_code = status_code
                    self._payload = payload

                def json(self):
                    return self._payload

            class _FakeClient:
                def __init__(self, timeout=None):
                    self.timeout = timeout

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def get(self, url, headers=None):
                    seen_requests.append(("GET", url, headers or {}))
                    return _FakeResp(
                        200,
                        {
                            "creator_section_dev": "DEV:{user_name}\n",
                            "creator_section_user": "USER:{user_name}\n",
                            "laugh_rule_dev": "LAUGH_DEV",
                            "laugh_rule_user": "LAUGH_USER",
                            "base_system_prompt": "PRIVATE:{assistant_name}|{creator_section}|{laugh_rule}|{git_author_string}",
                        },
                    )

                def post(self, url, headers=None, json=None):
                    seen_requests.append(("POST", url, headers or {}, json))
                    return _FakeResp(200, {"snippet": "Серверный фрагмент лора из akira-hub"})

            with patch("services.persona_provider.get_hub_base_url", return_value="https://hub.example.test"), \
                    patch("services.persona_provider.get_hub_client_token", return_value="tok-123"), \
                    patch("services.persona_provider.httpx.Client", _FakeClient):
                refreshed = provider.refresh_from_hub(force=True)
                self.assertIsNotNone(refreshed)
                self.assertTrue(cache_file.exists())
                disk_text = cache_file.read_text(encoding="utf-8")
                self.assertTrue(disk_text.startswith("AKIRA_ENC_V1:"))
                self.assertNotIn("PRIVATE:", disk_text)

                reloaded_provider = PersonaProvider(cache_path=cache_file)
                reloaded_cfg = reloaded_provider.get_persona_config(allow_remote=False)
                self.assertIn("PRIVATE:", reloaded_cfg.get("base_system_prompt", ""))

                with patch("services.persona_provider.get_hw_fingerprint", return_value="f" * 64):
                    other_machine = PersonaProvider(cache_path=cache_file)
                    fallback_cfg = other_machine.get_persona_config(allow_remote=False)
                    self.assertNotIn("PRIVATE:", fallback_cfg.get("base_system_prompt", ""))

                private_prompt = provider.build_system_prompt(
                    {"user_name": "Автор", "user_gender": "male", "is_developer": True},
                    git_author_string="Akira <akira@example.com>",
                )
                self.assertIn("PRIVATE:Акира", private_prompt)
                self.assertIn("DEV:Автор", private_prompt)
                self.assertIn("LAUGH_DEV", private_prompt)

                lore_hit = provider.search_remote_lore("расскажи о себе", top_k=2)
                self.assertEqual(lore_hit, "Серверный фрагмент лора из akira-hub")

            self.assertEqual(seen_requests[0][0], "GET")
            self.assertEqual(seen_requests[0][1], "https://hub.example.test/api/persona-config")
            self.assertEqual(seen_requests[0][2].get("X-Akira-Client-Token"), "tok-123")
            self.assertEqual(seen_requests[1][0], "POST")
            self.assertEqual(seen_requests[1][1], "https://hub.example.test/api/lore/search")

    def test_03_creator_key_verification_env_private_and_remote(self):
        from core.utils import config as cfg_mod

        secret_plain = "my-super-creator-passphrase"
        expected_hash = hashlib.sha256(secret_plain.encode("utf-8")).hexdigest()

        with tempfile.TemporaryDirectory(prefix="akira_creator_") as tmp:
            tmp_path = Path(tmp)
            cfg_dir = tmp_path / "configs"
            cfg_dir.mkdir(parents=True)
            key_file = cfg_dir / "creator.key"
            key_file.write_text(secret_plain, encoding="utf-8")

            with patch.object(cfg_mod, "USER_DATA_DIR", str(tmp_path)), \
                    patch.object(cfg_mod, "CONFIG_DIR", str(cfg_dir)), \
                    patch.object(cfg_mod, "CREATOR_KEY_FILE", str(key_file)), \
                    patch.object(cfg_mod, "APP_DIR", str(tmp_path)), \
                    patch.object(cfg_mod, "ROOT_DIR", str(tmp_path)), \
                    patch.dict(os.environ, {"AKIRA_CREATOR_KEY_HASHES": expected_hash}, clear=False):
                self.assertTrue(cfg_mod.is_creator_key_valid())

            cfg_mod._REMOTE_CREATOR_VERIFY_CACHE.clear()

            class _FakeUrlResp:
                status = 200

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def read(self):
                    return json.dumps({"is_developer": True}).encode("utf-8")

            seen_urls = []

            def _fake_urlopen(req, timeout=None):
                seen_urls.append((req.full_url, json.loads(req.data.decode("utf-8"))))
                return _FakeUrlResp()

            with patch.object(cfg_mod, "USER_DATA_DIR", str(tmp_path)), \
                    patch.object(cfg_mod, "CONFIG_DIR", str(cfg_dir)), \
                    patch.object(cfg_mod, "CREATOR_KEY_FILE", str(key_file)), \
                    patch.object(cfg_mod, "APP_DIR", str(tmp_path)), \
                    patch.object(cfg_mod, "ROOT_DIR", str(tmp_path)), \
                    patch.dict(os.environ, {"AKIRA_HUB_URL": "https://hub.example.test", "AKIRA_CREATOR_KEY_HASHES": ""}, clear=False), \
                    patch("core.utils.config.urllib.request.urlopen", side_effect=_fake_urlopen):
                self.assertTrue(cfg_mod.is_creator_key_valid())
                self.assertEqual(len(seen_urls), 1)
                self.assertEqual(seen_urls[0][0], "https://hub.example.test/api/auth/verify-creator")
                self.assertEqual(seen_urls[0][1]["key_hash"], expected_hash)

    def test_04_lore_rag_template_fallback_and_remote_query(self):
        from core.nlp.generative.lore_rag import LoreRAG

        template_path = ROOT_DIR / "assets" / "akira_manifesto.template.md"
        self.assertTrue(template_path.exists())

        with tempfile.TemporaryDirectory(prefix="akira_lore_tpl_") as tmp:
            tmp_path = Path(tmp)
            missing_private = str(tmp_path / "missing_private.md")
            missing_asset = str(tmp_path / "missing_asset.md")

            def _fake_resource(*parts):
                if parts == ("assets", "akira_manifesto.template.md"):
                    return str(template_path)
                if parts == ("optimized_models", "lore_rag"):
                    return str(tmp_path / "lore_model")
                return missing_asset

            def _fake_user_data(*parts):
                if parts == ("private", "akira_manifesto.md"):
                    return missing_private
                return str(tmp_path.joinpath(*parts))

            with patch("core.nlp.generative.lore_rag.get_resource_path", side_effect=_fake_resource), \
                    patch("core.nlp.generative.lore_rag.get_user_data_path", side_effect=_fake_user_data), \
                    patch("core.nlp.generative.lore_rag._HAS_FASTEMBED", False), \
                    patch(
                        "services.persona_provider.persona_provider.search_remote_lore",
                        return_value="Ответ из удалённого манифеста",
                    ) as mock_remote:
                rag = LoreRAG()
                self.assertTrue(rag._using_template_only)
                self.assertEqual(rag.bible_path, str(template_path))
                hit = rag.get_relevant_lore("расскажи про манифест и характер личности")
                self.assertEqual(hit, "Ответ из удалённого манифеста")
                mock_remote.assert_called_once()


if __name__ == "__main__":
    unittest.main()
