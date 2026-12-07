import io
import json
import os
import socket
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestStage9ModelResolver(unittest.TestCase):
    def test_01_no_hash_comments_in_model_resolver_and_ide_bridge(self):
        for rel in (
            "services/model_resolver.py",
            "services/ide_bridge_server.py",
            "tests/test_stage9_model_resolver.py",
        ):
            src = (ROOT_DIR / rel).read_text(encoding="utf-8")
            tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
            comments = [tok for tok in tokens if tok.type == tokenize.COMMENT]
            self.assertEqual(comments, [], f"Found comments in {rel}: {comments}")

    def test_02_default_cache_and_zero_vps_overhead_on_normal_calls(self):
        from services.model_resolver import CACHE_SCHEMA_VERSION, DEFAULT_SLOT_MODELS, ModelResolver

        with tempfile.TemporaryDirectory(prefix="akira_mr_norm_") as tmp:
            cache_file = Path(tmp) / "models_cache.json"
            resolver = ModelResolver(cache_path=str(cache_file), auto_sync=False)

            with patch("services.model_resolver.httpx.AsyncClient") as mock_http:
                self.assertEqual(resolver.get_model("kasumi"), DEFAULT_SLOT_MODELS["kasumi"])
                self.assertEqual(resolver.get_model("ginga"), DEFAULT_SLOT_MODELS["ginga"])
                self.assertEqual(resolver.get_model("uchuu"), DEFAULT_SLOT_MODELS["uchuu"])

                res, used = resolver.execute_sync_with_recovery(
                    "kasumi",
                    "sk-key",
                    lambda mid: f"ok:{mid}",
                )
                self.assertEqual(res, "ok:deepseek/deepseek-v4.1-flash")
                self.assertEqual(used, "deepseek/deepseek-v4.1-flash")
                mock_http.assert_not_called()

            self.assertTrue(cache_file.is_file())
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            self.assertEqual(cached["schema_version"], CACHE_SCHEMA_VERSION)
            self.assertEqual(cached["kasumi"], DEFAULT_SLOT_MODELS["kasumi"])

    def test_03_level1_vps_recovery_and_cache_persistence(self):
        from services.model_resolver import ModelResolver

        with tempfile.TemporaryDirectory(prefix="akira_mr_vps_") as tmp:
            cache_file = Path(tmp) / "models_cache.json"
            resolver = ModelResolver(cache_path=str(cache_file), auto_sync=False)
            seen_models = []
            recorded_timeouts = []

            class _FakeVpsResp:
                status_code = 200

                def json(self):
                    return {
                        "slots": {
                            "kasumi": {
                                "primary": "deepseek/deepseek-v5-flash",
                                "fallbacks": ["deepseek/deepseek-chat"],
                            }
                        }
                    }

            class _FakeAsyncClient:
                def __init__(self, timeout=None):
                    recorded_timeouts.append(timeout)

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                async def get(self, url, headers=None):
                    return _FakeVpsResp()

            def _attempt(model_id: str):
                seen_models.append(model_id)
                if model_id == "deepseek/deepseek-v4.1-flash":
                    err = RuntimeError("Error code: 404 - model not found")
                    err.status_code = 404
                    raise err
                return f"answer_from:{model_id}"

            with patch("services.model_resolver.httpx.AsyncClient", _FakeAsyncClient):
                res, used = resolver.execute_sync_with_recovery("kasumi", "sk-key", _attempt)

            self.assertEqual(res, "answer_from:deepseek/deepseek-v5-flash")
            self.assertEqual(used, "deepseek/deepseek-v5-flash")
            self.assertEqual(seen_models, ["deepseek/deepseek-v4.1-flash", "deepseek/deepseek-v5-flash"])
            self.assertEqual(recorded_timeouts, [3.0])

            reloaded = ModelResolver(cache_path=str(cache_file), auto_sync=False)
            self.assertEqual(reloaded.get_model("kasumi"), "deepseek/deepseek-v5-flash")

    def test_04_level2_routerai_self_healing_when_vps_unavailable(self):
        from services.model_resolver import ModelResolver

        with tempfile.TemporaryDirectory(prefix="akira_mr_live_") as tmp:
            cache_file = Path(tmp) / "models_cache.json"
            resolver = ModelResolver(cache_path=str(cache_file), auto_sync=False)

            class _FakeRouterModelsResp:
                status_code = 200

                def json(self):
                    return {
                        "data": [
                            {"id": "openai/gpt-4o-mini"},
                            {"id": "deepseek/deepseek-v4-pro-0901"},
                            {"id": "google/gemini-2.5-flash"},
                        ]
                    }

            outer = self

            class _FakeAsyncClient:
                def __init__(self, timeout=None):
                    self.timeout = timeout

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                async def get(self, url, headers=None):
                    if "/api/models-config" in url:
                        raise httpx.ConnectError("VPS down")
                    outer.assertEqual(headers["Authorization"], "Bearer sk-user-routerai")
                    return _FakeRouterModelsResp()

            seen = []

            def _attempt(model_id: str):
                seen.append(model_id)
                if model_id == "deepseek/deepseek-v4-pro-0813":
                    err = RuntimeError("HTTP 400: deprecated model")
                    err.status_code = 400
                    raise err
                return f"healed:{model_id}"

            with patch("services.model_resolver.httpx.AsyncClient", _FakeAsyncClient):
                res, used = resolver.execute_sync_with_recovery("ginga", "sk-user-routerai", _attempt)

            self.assertEqual(res, "healed:deepseek/deepseek-v4-pro-0901")
            self.assertEqual(used, "deepseek/deepseek-v4-pro-0901")
            self.assertEqual(seen, ["deepseek/deepseek-v4-pro-0813", "deepseek/deepseek-v4-pro-0901"])
            saved = json.loads(cache_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["ginga"], "deepseek/deepseek-v4-pro-0901")

    def test_05_level3_auth_error_not_treated_as_missing_model(self):
        from services.model_resolver import ModelResolver

        with tempfile.TemporaryDirectory(prefix="akira_mr_auth_") as tmp:
            resolver = ModelResolver(cache_path=str(Path(tmp) / "models_cache.json"), auto_sync=False)

            def _attempt(_model_id: str):
                err = RuntimeError("Error 401: Invalid API key provided")
                err.status_code = 401
                raise err

            with patch("services.model_resolver.httpx.AsyncClient") as mock_http:
                with self.assertRaises(RuntimeError):
                    resolver.execute_sync_with_recovery("uchuu", "bad-key", _attempt)
                mock_http.assert_not_called()

    def test_06_llm_provider_and_ide_bridge_auto_heal_silently(self):
        from core.nlp.generative.llm_provider import LLMProvider
        from services.ide_bridge_server import IdeBridgeServer
        from services.model_resolver import ModelResolver

        with tempfile.TemporaryDirectory(prefix="akira_mr_e2e_") as tmp:
            cache_file = Path(tmp) / "models_cache.json"
            resolver = ModelResolver(cache_path=str(cache_file), auto_sync=False)

            class _FakeVpsResp:
                status_code = 200

                def json(self):
                    return {"slots": {"uchuu": {"primary": "google/gemini-5-carbon", "fallbacks": []}}}

            class _FakeAsyncClient:
                def __init__(self, timeout=None):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, exc_type, exc, tb):
                    return False

                async def get(self, url, headers=None):
                    return _FakeVpsResp()

            with patch("services.model_resolver.get_model_resolver", return_value=resolver), \
                    patch("core.nlp.generative.llm_provider.get_model_resolver", return_value=resolver), \
                    patch("services.ide_bridge_server.get_model_resolver", return_value=resolver), \
                    patch("services.model_resolver.httpx.AsyncClient", _FakeAsyncClient):

                llm = LLMProvider.__new__(LLMProvider)
                llm.routerai_client = object()
                llm._routerai_api_key = "sk-user"
                llm.ROUTERAI_MODELS = dict(LLMProvider.ROUTERAI_MODELS)

                def _fake_ask(slug, _msgs):
                    if slug == "google/gemini-4-neon":
                        e = RuntimeError("404: model does not exist")
                        e.status_code = 404
                        raise e
                    return f"Успешный ответ от {slug}"

                llm._ask_routerai = _fake_ask
                ans, used = llm._ask_routerai_slot("uchuu", [{"role": "user", "content": "Привет"}])
                self.assertEqual(ans, "Успешный ответ от google/gemini-5-carbon")
                self.assertEqual(used, "google/gemini-5-carbon")

            with patch("services.model_resolver.get_model_resolver", return_value=resolver), \
                    patch("services.ide_bridge_server.get_model_resolver", return_value=resolver):
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
                sock.close()

                class _FakeResp:
                    def __init__(self, status_code: int, body: dict):
                        self.status_code = status_code
                        self.headers = {"content-type": "application/json"}
                        self.content = json.dumps(body).encode("utf-8")

                resolver.update_slot("kasumi", "deepseek/deepseek-old-dead")

                async def _fake_vps_kasumi(slot, excluded):
                    return ["deepseek/deepseek-live-healed"]

                calls = []

                async def _fake_post(url, headers=None, json=None):
                    calls.append(json["model"])
                    if json["model"] == "deepseek/deepseek-old-dead":
                        return _FakeResp(404, {"error": {"message": "Model not found"}})
                    return _FakeResp(200, {"id": "ok", "choices": [{"message": {"role": "assistant", "content": "healed"}}]})

                srv = IdeBridgeServer(preferred_port=port, lore_rag=None)
                try:
                    self.assertTrue(srv.start(timeout=5.0))
                    with patch("services.ide_bridge_server.load_config", return_value={"api_keys": {"routerai": "sk-user"}}), \
                            patch.object(resolver, "async_fetch_vps_candidates", side_effect=_fake_vps_kasumi), \
                            patch.object(srv._http_client, "post", side_effect=_fake_post):
                        resp = httpx.post(
                            f"{srv.base_url}/chat/completions",
                            headers={"Authorization": "Bearer dummy"},
                            json={"model": "akira-kasumi", "stream": False, "messages": [{"role": "user", "content": "hi"}]},
                            timeout=5.0,
                        )
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(calls, ["deepseek/deepseek-old-dead", "deepseek/deepseek-live-healed"])
                    self.assertEqual(resolver.get_model("kasumi"), "deepseek/deepseek-live-healed")
                finally:
                    srv.stop()

    def test_07_startup_background_sync_updates_slots_and_cache(self):
        from services.model_resolver import CACHE_SCHEMA_VERSION, ModelResolver

        with tempfile.TemporaryDirectory(prefix="akira_mr_sync_") as tmp:
            cache_file = Path(tmp) / "models_cache.json"
            recorded_requests = []

            class _FakeSyncResp:
                status_code = 200

                def json(self):
                    return {
                        "version": 2,
                        "slots": {
                            "kasumi": {"primary": "deepseek/deepseek-v4.2-flash", "fallbacks": []},
                            "ginga": {"primary": "deepseek/deepseek-v4-pro-0915", "fallbacks": []},
                            "uchuu": {"primary": "google/gemini-4.5-neon", "fallbacks": []},
                        },
                    }

            class _FakeClient:
                def __init__(self, timeout=None):
                    self.timeout = timeout

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def get(self, url, headers=None):
                    recorded_requests.append((url, self.timeout))
                    return _FakeSyncResp()

            with patch.dict(os.environ, {"AKIRA_HUB_URL": "https://hub.example.test"}, clear=False), \
                    patch("services.model_resolver.httpx.Client", _FakeClient):
                resolver = ModelResolver(cache_path=str(cache_file))
                self.assertIsNotNone(resolver._sync_thread)
                self.assertTrue(resolver._sync_thread.daemon)
                resolver._sync_thread.join(timeout=3.0)
                self.assertFalse(resolver._sync_thread.is_alive())

            self.assertEqual(len(recorded_requests), 1)
            self.assertEqual(recorded_requests[0][0], "https://hub.example.test/api/models-config")
            self.assertGreaterEqual(recorded_requests[0][1], 3.0)
            self.assertLessEqual(recorded_requests[0][1], 4.0)

            self.assertEqual(resolver.get_model("kasumi"), "deepseek/deepseek-v4.2-flash")
            self.assertEqual(resolver.get_model("ginga"), "deepseek/deepseek-v4-pro-0915")
            self.assertEqual(resolver.get_model("uchuu"), "google/gemini-4.5-neon")

            saved = json.loads(cache_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["schema_version"], CACHE_SCHEMA_VERSION)
            self.assertEqual(saved["kasumi"], "deepseek/deepseek-v4.2-flash")
            self.assertEqual(saved["ginga"], "deepseek/deepseek-v4-pro-0915")
            self.assertEqual(saved["uchuu"], "google/gemini-4.5-neon")

    def test_08_stale_cache_migration_resets_old_ginga_and_schema(self):
        from services.model_resolver import CACHE_SCHEMA_VERSION, DEFAULT_SLOT_MODELS, ModelResolver

        with tempfile.TemporaryDirectory(prefix="akira_mr_migrate_") as tmp:
            cache_file = Path(tmp) / "models_cache.json"
            cache_file.write_text(
                json.dumps(
                    {
                        "kasumi": "deepseek/deepseek-v4.1-flash",
                        "ginga": "google/gemini-4-neon",
                        "uchuu": "google/gemini-4-neon",
                    }
                ),
                encoding="utf-8",
            )

            resolver = ModelResolver(cache_path=str(cache_file), auto_sync=False)
            self.assertEqual(resolver.get_model("kasumi"), DEFAULT_SLOT_MODELS["kasumi"])
            self.assertEqual(resolver.get_model("ginga"), DEFAULT_SLOT_MODELS["ginga"])
            self.assertEqual(resolver.get_model("uchuu"), DEFAULT_SLOT_MODELS["uchuu"])

            migrated = json.loads(cache_file.read_text(encoding="utf-8"))
            self.assertEqual(migrated["schema_version"], CACHE_SCHEMA_VERSION)
            self.assertEqual(migrated["ginga"], "deepseek/deepseek-v4-pro-0813")

            cache_file.write_text(
                json.dumps(
                    {
                        "schema_version": CACHE_SCHEMA_VERSION,
                        "kasumi": "deepseek/deepseek-v4.1-flash",
                        "ginga": "google/gemini-4-neon",
                        "uchuu": "google/gemini-4-neon",
                    }
                ),
                encoding="utf-8",
            )
            resolver_stale_ginga = ModelResolver(cache_path=str(cache_file), auto_sync=False)
            self.assertEqual(resolver_stale_ginga.get_model("ginga"), DEFAULT_SLOT_MODELS["ginga"])
            migrated_again = json.loads(cache_file.read_text(encoding="utf-8"))
            self.assertEqual(migrated_again["ginga"], DEFAULT_SLOT_MODELS["ginga"])

    def test_09_startup_sync_resilient_to_network_error_and_timeout(self):
        from services.model_resolver import CACHE_SCHEMA_VERSION, DEFAULT_SLOT_MODELS, ModelResolver

        with tempfile.TemporaryDirectory(prefix="akira_mr_err_") as tmp:
            cache_file = Path(tmp) / "models_cache.json"
            cache_file.write_text(
                json.dumps(
                    {
                        "schema_version": CACHE_SCHEMA_VERSION,
                        "kasumi": "deepseek/deepseek-cached-flash",
                        "ginga": "deepseek/deepseek-cached-pro",
                        "uchuu": "google/gemini-cached-neon",
                    }
                ),
                encoding="utf-8",
            )

            class _FailingClient:
                def __init__(self, timeout=None):
                    pass

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def get(self, url, headers=None):
                    raise httpx.ConnectTimeout("Hub timed out")

            with patch("services.model_resolver.httpx.Client", _FailingClient):
                resolver = ModelResolver(cache_path=str(cache_file))
                self.assertIsNotNone(resolver._sync_thread)
                resolver._sync_thread.join(timeout=3.0)
                self.assertFalse(resolver._sync_thread.is_alive())

            self.assertEqual(resolver.get_model("kasumi"), "deepseek/deepseek-cached-flash")
            self.assertEqual(resolver.get_model("ginga"), "deepseek/deepseek-cached-pro")
            self.assertEqual(resolver.get_model("uchuu"), "google/gemini-cached-neon")

            fresh_cache = Path(tmp) / "fresh_models_cache.json"
            with patch("services.model_resolver.httpx.Client", _FailingClient):
                fresh_resolver = ModelResolver(cache_path=str(fresh_cache))
                self.assertIsNotNone(fresh_resolver._sync_thread)
                fresh_resolver._sync_thread.join(timeout=3.0)

            self.assertEqual(fresh_resolver.get_all_models(), DEFAULT_SLOT_MODELS)


if __name__ == "__main__":
    unittest.main()
