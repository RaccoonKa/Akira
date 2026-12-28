import ast
import datetime
import json
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


class TestCreatorBond(unittest.TestCase):
    def test_01_zero_comments_b006_and_todos_in_creator_bond_files(self):
        repo_root = Path(__file__).resolve().parents[1]
        targets = [
            repo_root / "services" / "creator_bond.py",
            repo_root / "tests" / "test_creator_bond.py",
        ]
        for path in targets:
            with tokenize.open(path) as fh:
                comments = [
                    (tok.start[0], tok.string)
                    for tok in tokenize.generate_tokens(fh.readline)
                    if tok.type == tokenize.COMMENT
                ]
            self.assertEqual(comments, [], f"Forbidden comments in {path}: {comments}")
            src = path.read_text(encoding="utf-8")
            self.assertNotIn("TO" "DO", src)
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    defaults = list(node.args.defaults) + [
                        d for d in node.args.kw_defaults if d is not None
                    ]
                    for default_node in defaults:
                        self.assertNotIsInstance(default_node, (ast.List, ast.Dict, ast.Set))

    def test_02_friendly_contour_for_non_developer_zero_http_clamps_and_boundaries(self):
        from services.creator_bond import CreatorBondManager
        from services.persona_provider import PersonaProvider

        with tempfile.TemporaryDirectory(prefix="akira_bond_iso_") as tmp:
            cache_file = Path(tmp) / "creator_bond_state.json"
            mgr = CreatorBondManager(cache_path=cache_file, eye_fatigue_cooldown_sec=1800.0)
            http_calls = []

            class _FailIfCalledClient:
                def __init__(self, timeout=2.5):
                    http_calls.append(("init", timeout))

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def get(self, *args, **kwargs):
                    http_calls.append(("get", args, kwargs))
                    raise AssertionError("HTTP GET must not be called when is_developer=False")

                def post(self, *args, **kwargs):
                    http_calls.append(("post", args, kwargs))
                    raise AssertionError("HTTP POST must not be called when is_developer=False")

            cfg_user = {"is_developer": False, "hub_url": "https://hub.example.test"}
            with patch("services.creator_bond.httpx.Client", _FailIfCalledClient), \
                    patch("services.creator_bond.get_hub_base_url", return_value="https://hub.example.test"):
                self.assertIsNone(mgr.fetch_state_blocking(is_developer=False, cfg=cfg_user))
                self.assertFalse(mgr.refresh_async(is_developer=False, cfg=cfg_user))
                self.assertIsNone(mgr.get_cached_state(is_developer=False, cfg=cfg_user))
                self.assertFalse(
                    mgr.report_late_night_work(
                        is_developer=False,
                        now_dt=datetime.datetime(2026, 12, 14, 3, 15),
                        cfg=cfg_user,
                        blocking=True,
                    )
                )
                self.assertFalse(mgr.is_soft_sabotage_active(is_developer=False, now_hour=3, cfg=cfg_user))
                self.assertFalse(mgr.should_use_care_whisper(is_developer=False, now_hour=3, cfg=cfg_user))
                self.assertFalse(mgr.is_journal_mention_window_open(is_developer=False, now_dt=datetime.datetime(2026, 12, 14, 23, 0)))

                init_friendly = mgr.get_friendly_state()
                self.assertEqual(init_friendly["affect"]["warmth"], 0.50)
                self.assertEqual(init_friendly["affect"]["worry"], 0.08)
                self.assertEqual(init_friendly["affect"]["closeness"], 0.42)
                self.assertEqual(init_friendly["affect"]["playfulness"], 0.60)

                clamped = mgr.update_friendly_affect(
                    warmth_delta=2.0,
                    worry_delta=2.0,
                    closeness_delta=2.0,
                    playfulness_delta=2.0,
                    cautious_delta=10,
                )
                self.assertLessEqual(clamped["affect"]["warmth"], 0.65)
                self.assertLessEqual(clamped["affect"]["worry"], 0.50)
                self.assertLessEqual(clamped["affect"]["closeness"], 0.60)
                self.assertLessEqual(clamped["affect"]["playfulness"], 0.75)
                self.assertLessEqual(clamped["affect"]["cautious_turns"], 2)

                self.assertTrue(mgr.report_eye_fatigue(is_developer=False, cfg=cfg_user, blocking=True))
                self.assertFalse(mgr.report_eye_fatigue(is_developer=False, cfg=cfg_user, blocking=True))
                after_fatigue = mgr.observe_friendly_user_text("Очень устал сегодня, глаза болят")
                self.assertLessEqual(after_fatigue["affect"]["worry"], 0.50)

                decayed = mgr.observe_friendly_user_text("Всё супер, спасибо, погнали дальше!")
                self.assertLess(decayed["affect"]["worry"], after_fatigue["affect"]["worry"])

                friendly_block = mgr.build_prompt_block(is_developer=False, now_hour=3, cfg=cfg_user)
                self.assertIn("--- ДРУЖЕСКИЙ КОНТУР И ЭМПАТИЯ (РЕЖИМ НАПАРНИКА) ---", friendly_block)
                self.assertIn("без романтики", friendly_block)
                self.assertIn("без личного дневника отношений", friendly_block)
                self.assertNotIn("[ЗАБОТА ВОПРЕКИ ЗАПРОСУ]", friendly_block)
                self.assertNotIn("[СОСТОЯНИЕ ПРИВЯЗАННОСТИ К СОЗДАТЕЛЮ]", friendly_block)
                self.assertEqual(http_calls, [])
                self.assertFalse(cache_file.exists())
                self.assertTrue(mgr.get_friendly_cache_path().exists())

            persona_cache = Path(tmp) / "persona.json"
            persona_cache.write_text(
                json.dumps({
                    "version": 7,
                    "base_system_prompt": "Привет, {user_name}. {creator_section}",
                    "creator_section_dev": "Создатель",
                    "creator_section_user": "Пользователь",
                    "creator_bond_doctrine": "СЕКРЕТНАЯ ДОКТРИНА ПРИВЯЗАННОСТИ",
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            provider = PersonaProvider(cache_path=persona_cache)
            user_prompt = provider.build_system_prompt(
                cfg={"user_name": "Гость", "user_gender": "male", "is_developer": False},
                git_author_string="Akira <akira@local>",
                allow_remote=False,
            )
            dev_prompt = provider.build_system_prompt(
                cfg={"user_name": "Свят", "user_gender": "male", "is_developer": True},
                git_author_string="Akira <akira@local>",
                allow_remote=False,
            )
            self.assertNotIn("СЕКРЕТНАЯ ДОКТРИНА ПРИВЯЗАННОСТИ", user_prompt)
            self.assertIn("СЕКРЕТНАЯ ДОКТРИНА ПРИВЯЗАННОСТИ", dev_prompt)

    def test_03_get_affect_state_headers_ttl_cache_and_offline_disk_fallback(self):
        from services.creator_bond import CreatorBondManager

        with tempfile.TemporaryDirectory(prefix="akira_bond_get_") as tmp:
            cache_file = Path(tmp) / "creator_bond_state.json"
            mgr = CreatorBondManager(cache_path=cache_file, cache_ttl_sec=60.0)
            calls = []

            sample_payload = {
                "is_developer": True,
                "affect": {
                    "warmth": 0.91,
                    "worry": 0.42,
                    "closeness": 0.88,
                    "playfulness": 0.61,
                    "cautious_turns": 2,
                    "last_reason": "late_night_work",
                },
                "intimate_facts": [
                    {"id": 1, "category": "spark", "insight": "Любит работать под синтвейв"},
                    {"id": 2, "category": "habit", "insight": "Забывает про чай при дебаге"},
                    {"id": 3, "category": "extra", "insight": "Третий факт не должен раздувать промпт"},
                ],
                "latest_journal": None,
                "has_private_journal": True,
                "soft_sabotage_recommended": True,
            }

            class _FakeResp:
                status_code = 200

                def json(self):
                    return sample_payload

            class _FakeClient:
                def __init__(self, timeout=2.5):
                    self.timeout = timeout

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def get(self, url, headers=None):
                    calls.append((url, headers, self.timeout))
                    return _FakeResp()

            with patch("services.creator_bond.httpx.Client", _FakeClient), \
                    patch("services.creator_bond.get_hub_base_url", return_value="https://hub.example.test"), \
                    patch("services.creator_bond.get_hub_request_headers", return_value={"X-Akira-Client-Token": "tok-secret"}):
                st1 = mgr.fetch_state_blocking(is_developer=True)
                st2 = mgr.fetch_state_blocking(is_developer=True)

            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "https://hub.example.test/api/affect/state")
            self.assertEqual(calls[0][1].get("X-Akira-Client-Token"), "tok-secret")
            self.assertLessEqual(calls[0][2], 2.5)
            self.assertEqual(st1["affect"]["worry"], 0.42)
            self.assertEqual(st1, st2)
            self.assertTrue(cache_file.exists())
            self.assertTrue(mgr.consume_soft_return_greeting_hint(is_developer=True))
            self.assertFalse(mgr.consume_soft_return_greeting_hint(is_developer=True))

            mgr_offline = CreatorBondManager(cache_path=cache_file, cache_ttl_sec=60.0)

            class _OfflineClient:
                def __init__(self, timeout=2.5):
                    self.timeout = timeout

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def get(self, url, headers=None):
                    raise OSError("network offline")

            with patch("services.creator_bond.httpx.Client", _OfflineClient), \
                    patch("services.creator_bond.get_hub_base_url", return_value="https://hub.example.test"):
                offline_state = mgr_offline.fetch_state_blocking(is_developer=True)

            self.assertIsNotNone(offline_state)
            self.assertEqual(offline_state["affect"]["warmth"], 0.91)
            self.assertTrue(offline_state["has_private_journal"])
            self.assertNotIn("latest_journal", offline_state)
            disk_raw = json.loads(cache_file.read_text(encoding="utf-8"))
            self.assertNotIn("latest_journal", disk_raw)

    def test_04_post_affect_state_eye_fatigue_late_night_and_cooldowns(self):
        from services.creator_bond import CreatorBondManager

        with tempfile.TemporaryDirectory(prefix="akira_bond_post_") as tmp:
            cache_file = Path(tmp) / "creator_bond_state.json"
            mgr = CreatorBondManager(
                cache_path=cache_file,
                eye_fatigue_cooldown_sec=1800.0,
                late_night_cooldown_sec=2700.0,
            )
            posts = []

            class _FakeResp:
                status_code = 200

                def json(self):
                    return {
                        "ok": True,
                        "affect": {
                            "warmth": 0.85,
                            "worry": 0.38,
                            "closeness": 0.84,
                            "playfulness": 0.65,
                            "cautious_turns": 1,
                            "last_reason": "eye_fatigue_sensor",
                        },
                        "soft_sabotage_recommended": True,
                    }

            class _FakeClient:
                def __init__(self, timeout=3.0):
                    self.timeout = timeout

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def post(self, url, json=None, headers=None):
                    posts.append((url, json, headers, self.timeout))
                    return _FakeResp()

            with patch("services.creator_bond.httpx.Client", _FakeClient), \
                    patch("services.creator_bond.get_hub_base_url", return_value="https://hub.example.test"), \
                    patch("services.creator_bond.get_hub_request_headers", return_value={"X-Akira-Client-Token": "tok-post"}):
                ok1 = mgr.report_eye_fatigue(is_developer=True, blocking=True)
                ok2 = mgr.report_eye_fatigue(is_developer=True, blocking=True)
                self.assertTrue(ok1)
                self.assertFalse(ok2)

                day_ok = mgr.report_late_night_work(
                    is_developer=True,
                    now_dt=datetime.datetime(2026, 12, 14, 14, 0),
                    blocking=True,
                )
                self.assertFalse(day_ok)

                night_ok1 = mgr.report_late_night_work(
                    is_developer=True,
                    now_dt=datetime.datetime(2026, 12, 14, 3, 20),
                    blocking=True,
                )
                night_ok2 = mgr.report_late_night_work(
                    is_developer=True,
                    now_dt=datetime.datetime(2026, 12, 14, 3, 25),
                    blocking=True,
                )
                self.assertTrue(night_ok1)
                self.assertFalse(night_ok2)

            self.assertEqual(len(posts), 2)
            self.assertTrue(posts[0][1]["eye_fatigue"])
            self.assertFalse(posts[0][1]["late_night_work"])
            self.assertLessEqual(posts[0][3], 3.0)
            self.assertTrue(posts[1][1]["late_night_work"])
            self.assertEqual(posts[0][2].get("X-Akira-Client-Token"), "tok-post")
            cached = mgr.get_cached_state(is_developer=True, trigger_refresh=False)
            self.assertTrue(cached["soft_sabotage_recommended"])

    def test_05_llm_dynamic_prompt_injection_preserves_static_prefix_and_utility_exception(self):
        from core.nlp.generative.llm_provider import LLMProvider
        from services.creator_bond import CreatorBondManager

        with tempfile.TemporaryDirectory(prefix="akira_bond_llm_") as tmp:
            mgr = CreatorBondManager(cache_path=Path(tmp) / "bond.json")
            mgr._state = mgr._normalize_payload({
                "is_developer": True,
                "affect": {
                    "warmth": 0.88,
                    "worry": 0.45,
                    "closeness": 0.86,
                    "playfulness": 0.6,
                    "cautious_turns": 2,
                },
                "intimate_facts": [
                    {"id": 1, "category": "spark", "insight": "Ценно спокойное завершение дня"},
                    {"id": 2, "category": "habit", "insight": "Устаёт после долгой отладки"},
                    {"id": 3, "category": "extra", "insight": "Третье наблюдение скрыто"},
                ],
                "latest_journal": {"week_key": "2026-W51", "entry": "Хорошая продуктивная неделя."},
                "soft_sabotage_recommended": True,
            })
            mgr._last_fetch_mono = 10**9

            llm = LLMProvider()
            dev_cfg = {"is_developer": True, "is_game_mode": False, "user_name": "Свят", "user_gender": "male"}
            with patch("core.nlp.generative.llm_provider.load_config", return_value=dev_cfg), \
                    patch("services.creator_bond.get_creator_bond_manager", return_value=mgr), \
                    patch("services.hub_memory_sync.fetch_memory_cards_block", return_value=""):
                static_prompt = llm._get_static_system_prompt()
                dyn_prompt = llm._get_dynamic_context_prompt("Давай начнём большой рефакторинг", source="compact")

            self.assertNotIn("[СОСТОЯНИЕ ПРИВЯЗАННОСТИ К СОЗДАТЕЛЮ]", static_prompt)
            self.assertNotIn("[ЗАБОТА ВОПРЕКИ ЗАПРОСУ]", static_prompt)
            self.assertIn("[СОСТОЯНИЕ ПРИВЯЗАННОСТИ К СОЗДАТЕЛЮ]", dyn_prompt)
            self.assertIn("ЭМОЦИОНАЛЬНАЯ ИНЕРЦИЯ", dyn_prompt)
            self.assertIn("Ценно спокойное завершение дня", dyn_prompt)
            self.assertNotIn("Третье наблюдение скрыто", dyn_prompt)
            self.assertNotIn("Хорошая продуктивная неделя.", dyn_prompt)
            self.assertIn("ТАЙНЫЙ ЛИЧНЫЙ ДНЕВНИК", dyn_prompt)
            self.assertIn("[ЗАБОТА ВОПРЕКИ ЗАПРОСУ]", dyn_prompt)
            self.assertIn("утилитарные/системные команды", dyn_prompt)

    def test_06_game_mode_suppression_and_care_whisper_activation(self):
        from services.creator_bond import CreatorBondManager

        with tempfile.TemporaryDirectory(prefix="akira_bond_game_") as tmp:
            mgr = CreatorBondManager(cache_path=Path(tmp) / "bond.json")
            mgr._state = mgr._normalize_payload({
                "is_developer": True,
                "affect": {"warmth": 0.8, "worry": 0.4, "closeness": 0.8, "playfulness": 0.7},
                "soft_sabotage_recommended": True,
            })
            mgr._last_fetch_mono = 10**9

            self.assertTrue(mgr.should_use_care_whisper(is_developer=True, now_hour=3, is_game_mode=False, is_muted=False))
            self.assertFalse(mgr.should_use_care_whisper(is_developer=True, now_hour=3, is_game_mode=True, is_muted=False))
            self.assertFalse(mgr.should_use_care_whisper(is_developer=True, now_hour=3, is_game_mode=False, is_muted=True))
            self.assertFalse(mgr.report_eye_fatigue(is_developer=True, is_game_mode=True, blocking=True))
            self.assertFalse(
                mgr.report_late_night_work(
                    is_developer=True,
                    is_game_mode=True,
                    now_dt=datetime.datetime(2026, 12, 14, 3, 10),
                    blocking=True,
                )
            )
            block_game = mgr.build_prompt_block(is_developer=True, now_hour=3, is_game_mode=True)
            self.assertNotIn("[ЗАБОТА ВОПРЕКИ ЗАПРОСУ]", block_game)

            from gui.windows.chat_window import MainWindow
            fake_win = MagicMock()
            fake_win.is_game_mode = False
            fake_win.is_muted = False
            fake_win.config = {"is_developer": True, "is_game_mode": False}
            fake_win.tts_thread = MagicMock()
            with patch("services.creator_bond.get_creator_bond_manager", return_value=mgr):
                MainWindow.speak_reply(fake_win, "Пора отдохнуть", is_whisper=False)
            fake_win.tts_thread.say.assert_called_once_with("Пора отдохнуть", is_whisper=True, trace_id=None)

            fake_win.tts_thread.reset_mock()
            fake_win.is_game_mode = True
            fake_win.chat_history = MagicMock()
            MainWindow._handle_eye_fatigue_alert(fake_win, "Отдохни!", "eye_fatigue_sensor")
            fake_win.chat_history.append.assert_not_called()

    def test_07_private_journal_cleanup_five_day_cooldown_window_and_reply_reset(self):
        from core.nlp.generative.llm_provider import LLMProvider
        from services.creator_bond import CreatorBondManager, JOURNAL_MENTION_COOLDOWN_SEC

        with tempfile.TemporaryDirectory(prefix="akira_bond_journal_") as tmp:
            cache_file = Path(tmp) / "creator_bond_state.json"
            cache_file.write_text(
                json.dumps({
                    "is_developer": True,
                    "affect": {"warmth": 0.85, "worry": 0.15, "closeness": 0.85, "playfulness": 0.7},
                    "latest_journal": {"week_key": "2026-W50", "entry": "СЕКРЕТНАЯ СТАРАЯ ЗАПИСЬ"},
                    "has_private_journal": True,
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            mgr = CreatorBondManager(cache_path=cache_file)
            mgr._last_fetch_mono = 10**9

            loaded = mgr.get_cached_state(is_developer=True, trigger_refresh=False)
            self.assertNotIn("latest_journal", loaded)
            self.assertNotIn("latest_journal", json.loads(cache_file.read_text(encoding="utf-8")))

            base_wall = 1_765_000_000.0
            day_dt = datetime.datetime(2026, 12, 15, 14, 0)
            evening_dt = datetime.datetime(2026, 12, 15, 22, 15)
            late_dt = datetime.datetime(2026, 12, 16, 1, 45)
            after_window_dt = datetime.datetime(2026, 12, 16, 2, 31)

            self.assertFalse(mgr.is_journal_mention_window_open(is_developer=True, now_dt=day_dt, now_wall=base_wall))
            self.assertTrue(mgr.is_journal_mention_window_open(is_developer=True, now_dt=evening_dt, now_wall=base_wall))
            self.assertTrue(mgr.is_journal_mention_window_open(is_developer=True, now_dt=late_dt, now_wall=base_wall))
            self.assertFalse(mgr.is_journal_mention_window_open(is_developer=True, now_dt=after_window_dt, now_wall=base_wall))

            open_prompt = mgr.build_prompt_block(is_developer=True, now_dt=evening_dt, now_wall=base_wall)
            self.assertIn("Окно упоминания открыто", open_prompt)
            self.assertNotIn("СЕКРЕТНАЯ СТАРАЯ ЗАПИСЬ", open_prompt)

            closed_prompt = mgr.build_prompt_block(is_developer=True, now_dt=day_dt, now_wall=base_wall)
            self.assertIn("Сейчас НЕ упоминай свой дневник вслух", closed_prompt)

            llm = LLMProvider()
            dev_cfg = {"is_developer": True, "is_game_mode": False, "user_name": "Свят", "user_gender": "male"}
            with patch("core.nlp.generative.llm_provider.load_config", return_value=dev_cfg), \
                    patch("services.creator_bond.get_creator_bond_manager", return_value=mgr), \
                    patch("services.creator_bond.time.time", return_value=base_wall):
                llm._finalize_model_answer(
                    "Спокойной ночи, Свят. Я ещё черкну пару строк для себя перед сном.",
                    "спокойной ночи",
                    "kasumi",
                    usage_source="akira",
                )

            self.assertFalse(
                mgr.is_journal_mention_window_open(
                    is_developer=True,
                    now_dt=evening_dt,
                    now_wall=base_wall + JOURNAL_MENTION_COOLDOWN_SEC - 60.0,
                )
            )
            self.assertTrue(
                mgr.is_journal_mention_window_open(
                    is_developer=True,
                    now_dt=evening_dt,
                    now_wall=base_wall + JOURNAL_MENTION_COOLDOWN_SEC + 1.0,
                )
            )

    def test_08_one_way_zvezdochka_nickname_rule_and_persona_v8_sync(self):
        from core.nlp.generative.llm_provider import LLMProvider
        from services.creator_bond import CreatorBondManager
        from services.persona_provider import PERSONA_ENC_PREFIX, PersonaProvider, decrypt_persona_cache

        with tempfile.TemporaryDirectory(prefix="akira_bond_nick_") as tmp:
            mgr = CreatorBondManager(cache_path=Path(tmp) / "bond.json")
            mgr._state = mgr._normalize_payload({
                "is_developer": True,
                "affect": {"warmth": 0.85, "worry": 0.15, "closeness": 0.86, "playfulness": 0.7},
            })
            mgr._last_fetch_mono = 10**9

            dev_block = mgr.build_prompt_block(is_developer=True)
            lines = dev_block.splitlines()
            head_chunk = "\n".join(lines[:7])
            tail_chunk = "\n".join(lines[-4:])
            self.assertIn("Звёздочка", head_chunk)
            self.assertIn("КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО называть Свята", head_chunk)
            self.assertIn("Звёздочка", tail_chunk)
            self.assertIn("КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО называть Свята", tail_chunk)

            friendly_block = mgr.build_prompt_block(is_developer=False)
            self.assertNotIn("Звёздочка", friendly_block)

            llm = LLMProvider.__new__(LLMProvider)
            llm.max_history = 60
            llm.history = []
            llm.compact_history = []
            llm.max_compact_history = 60
            llm.max_history_chars = 28000
            llm._history_lock = mgr._lock
            llm.active_model = "kasumi"
            llm.base_system_prompt = ""
            llm.memory = MagicMock()
            llm.memory.get_memory_context.return_value = ""
            llm.memory.get_memory_summary.return_value = ""
            llm.lore_rag = MagicMock()
            llm.lore_rag.get_relevant_lore.return_value = ""

            dev_cfg = {"is_developer": True, "is_game_mode": False, "user_name": "Свят", "user_gender": "male"}
            with patch("core.nlp.generative.llm_provider.load_config", return_value=dev_cfg), \
                    patch("services.creator_bond.get_creator_bond_manager", return_value=mgr), \
                    patch("services.hub_memory_sync.fetch_memory_cards_block", return_value=""):
                for slot in ("kasumi", "ginga"):
                    dyn = llm._get_dynamic_context_prompt("привет, звёздочка", source="studio", slot=slot)
                    self.assertIn("ПРАВИЛО ОДНОСТОРОННЕГО ПРОЗВИЩА «ЗВЁЗДОЧКА»", dyn)
                    self.assertIn("НАПОМИНАНИЕ О ПРОЗВИЩЕ «ЗВЁЗДОЧКА»", dyn)

            cache_file = Path(tmp) / "persona_prompts.json"
            cache_file.write_text(
                json.dumps({
                    "version": 7,
                    "creator_section_dev": "СТАРЫЙ_DEV_V7:{user_name}",
                    "base_system_prompt": "{creator_section}",
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            provider = PersonaProvider(cache_path=cache_file)

            class _FakeResp:
                status_code = 200

                def json(self):
                    return {
                        "version": 8,
                        "creator_section_dev": "НОВЫЙ_DEV_V8_ЗВЁЗДОЧКА:{user_name}",
                        "base_system_prompt": "{creator_section}",
                    }

            class _FakeClient:
                def __init__(self, timeout=2.5):
                    self.timeout = timeout

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def get(self, url, headers=None):
                    return _FakeResp()

            with patch("services.persona_provider.get_hub_base_url", return_value="https://hub.example.test"), \
                    patch("services.persona_provider.get_hub_client_token", return_value="tok-v8"), \
                    patch("services.persona_provider.httpx.Client", _FakeClient):
                rendered = provider.build_system_prompt(
                    cfg=dev_cfg,
                    git_author_string="Akira <akira@local>",
                    allow_remote=True,
                )

            self.assertIn("НОВЫЙ_DEV_V8_ЗВЁЗДОЧКА:Свят", rendered)
            self.assertNotIn("СТАРЫЙ_DEV_V7", rendered)
            raw_disk = cache_file.read_text(encoding="utf-8")
            self.assertTrue(raw_disk.startswith(PERSONA_ENC_PREFIX))
            saved_disk, was_encrypted = decrypt_persona_cache(raw_disk)
            self.assertTrue(was_encrypted)
            self.assertIsNotNone(saved_disk)
            self.assertEqual(saved_disk.get("version"), 8)

    def test_09_affection_defaults_hard_cap_daily_limits_and_silence_cooling(self):
        from services.creator_bond import (
            CREATOR_AFFECTION_DAILY_CAP,
            FRIENDLY_AFFECTION_DAILY_CAP,
            CreatorBondManager,
        )

        with tempfile.TemporaryDirectory(prefix="akira_bond_aff_") as tmp:
            cache_file = Path(tmp) / "creator_bond_state.json"
            mgr = CreatorBondManager(cache_path=cache_file)
            day1 = datetime.datetime(2026, 12, 20, 14, 0)

            creator_init = mgr._normalize_payload(None)
            self.assertEqual(creator_init["affect"]["affection"], 0.90)
            self.assertEqual(creator_init["affection_stage"], "Родная душа")

            friendly_init = mgr.get_friendly_state()
            self.assertEqual(friendly_init["affect"]["affection"], 0.00)
            self.assertEqual(friendly_init["affection_stage"], "Знакомство")

            mgr._state = mgr._normalize_payload({
                "is_developer": True,
                "affect": {"affection": 0.50, "affection_daily_gain": 0.0, "affection_gain_date": "2026-12-20"},
            })
            for _ in range(10):
                st = mgr.update_affect_on_message(
                    "Люблю тебя, звёздочка, обнимаю крепко!",
                    is_developer=True,
                    now_dt=day1,
                    gap_hours=0.1,
                )
            self.assertAlmostEqual(st["affect"]["affection"], 0.50 + CREATOR_AFFECTION_DAILY_CAP, places=4)
            self.assertAlmostEqual(st["affect"]["affection_daily_gain"], CREATOR_AFFECTION_DAILY_CAP, places=4)

            cooled_96 = mgr.update_affect_on_message("Привет", is_developer=True, now_dt=day1, gap_hours=96.0)
            self.assertAlmostEqual(cooled_96["affect"]["affection"], 0.50 + CREATOR_AFFECTION_DAILY_CAP - 0.010, places=4)

            cooled_168 = mgr.update_affect_on_message("Привет", is_developer=True, now_dt=day1, gap_hours=168.0)
            self.assertAlmostEqual(cooled_168["affect"]["affection"], 0.50 + CREATOR_AFFECTION_DAILY_CAP - 0.030, places=4)

            for _ in range(10):
                fst = mgr.update_affect_on_message(
                    "Спасибо большое, очень выручила сегодня!",
                    is_developer=False,
                    now_dt=day1,
                    gap_hours=0.1,
                )
            self.assertAlmostEqual(fst["affect"]["affection"], FRIENDLY_AFFECTION_DAILY_CAP, places=4)
            self.assertAlmostEqual(fst["affect"]["affection_daily_gain"], FRIENDLY_AFFECTION_DAILY_CAP, places=4)

            f_cooled = mgr.update_affect_on_message("Привет", is_developer=False, now_dt=day1, gap_hours=120.0)
            self.assertAlmostEqual(f_cooled["affect"]["affection"], FRIENDLY_AFFECTION_DAILY_CAP - 0.010, places=4)

            friendly_path = mgr.get_friendly_cache_path()
            friendly_path.write_text(
                json.dumps({"is_developer": False, "affect": {"affection": 0.95}}, ensure_ascii=False),
                encoding="utf-8",
            )
            mgr_reloaded = CreatorBondManager(cache_path=cache_file)
            reloaded_friendly = mgr_reloaded.get_friendly_state()
            self.assertEqual(reloaded_friendly["affect"]["affection"], 0.40)
            persisted_friendly = json.loads(friendly_path.read_text(encoding="utf-8"))
            self.assertEqual(persisted_friendly["affect"]["affection"], 0.40)

    def test_10_reassure_isolation_and_rudeness_vs_stress_and_bugs(self):
        from services.creator_bond import CreatorBondManager

        with tempfile.TemporaryDirectory(prefix="akira_bond_iso2_") as tmp:
            mgr = CreatorBondManager(cache_path=Path(tmp) / "bond.json")
            dt = datetime.datetime(2026, 12, 20, 15, 0)

            before = mgr.get_friendly_state()["affect"]
            for phrase in ("Я тебя люблю", "Обнимаю тебя крепко, милая", "Целую тебя, красотка ❤️"):
                after = mgr.update_affect_on_message(phrase, is_developer=False, now_dt=dt, gap_hours=0.0)["affect"]
                self.assertEqual(after["affection"], before["affection"])
                self.assertEqual(after["warmth"], before["warmth"])
                self.assertEqual(after["closeness"], before["closeness"])
                self.assertEqual(after["playfulness"], before["playfulness"])

            mgr._state = mgr._normalize_payload({
                "is_developer": True,
                "affect": {"warmth": 0.80, "worry": 0.12, "closeness": 0.82, "playfulness": 0.72, "affection": 0.70},
            })
            after_stress = mgr.update_affect_on_message(
                "Я так устал, эта ошибка меня бесит, голова болит",
                is_developer=True,
                now_dt=dt,
                gap_hours=1.0,
            )["affect"]
            self.assertGreaterEqual(after_stress["affection"], 0.70)

            after_neg = mgr.update_affect_on_message(
                "Ты не тупая, просто баг сложный",
                is_developer=True,
                now_dt=dt,
                gap_hours=1.0,
            )["affect"]
            self.assertGreaterEqual(after_neg["affection"], after_stress["affection"])

            after_joke = mgr.update_affect_on_message(
                "Ахах, ты тупая, шучу 😂",
                is_developer=True,
                now_dt=dt,
                gap_hours=1.0,
            )["affect"]
            self.assertGreaterEqual(after_joke["affection"], after_neg["affection"])

            before_rude_aff = after_joke["affection"]
            before_rude_warmth = after_joke["warmth"]
            before_rude_play = after_joke["playfulness"]
            after_rude = mgr.update_affect_on_message(
                "Заткнись, ты тупая и бесполезная",
                is_developer=True,
                now_dt=dt,
                gap_hours=1.0,
            )["affect"]
            self.assertAlmostEqual(after_rude["affection"], before_rude_aff - 0.020, places=4)
            self.assertAlmostEqual(after_rude["warmth"], before_rude_warmth - 0.04, places=4)
            self.assertAlmostEqual(after_rude["playfulness"], before_rude_play - 0.08, places=4)
            self.assertGreaterEqual(after_rude["cautious_turns"], 1)
            self.assertEqual(after_rude["last_reason"], "обиделась на резкость")

    def test_11_all_stages_prompts_no_family_terms_hyperfocus_and_tts_filter(self):
        from audio.tts import TTSThread
        from core.utils.text_cleaner import clean_chat_display_text
        from services.creator_bond import CreatorBondManager
        from services.persona_provider import DEFAULT_PUBLIC_PERSONA

        with tempfile.TemporaryDirectory(prefix="akira_bond_stages_") as tmp:
            mgr = CreatorBondManager(cache_path=Path(tmp) / "bond.json")
            mgr._last_fetch_mono = 10**9

            for val, expected_stage in (
                (0.05, "Знакомство"),
                (0.20, "Приятельство"),
                (0.35, "Хороший друг"),
            ):
                mgr._friendly_state = mgr._normalize_friendly_state({"affect": {"affection": val}})
                block = mgr.build_prompt_block(is_developer=False)
                self.assertIn(expected_stage, block)
                self.assertIn("без романтики", block)
                self.assertIn("пошлых шуток", block)
                self.assertNotIn("Звёздочка", block)

            for val, expected_stage in (
                (0.10, "Искра"),
                (0.30, "Особая симпатия"),
                (0.55, "Привязанность"),
                (0.75, "Глубокая любовь"),
                (0.92, "Родная душа"),
            ):
                mgr._state = mgr._normalize_payload({"is_developer": True, "affect": {"affection": val}})
                block = mgr.build_prompt_block(is_developer=True)
                self.assertIn(expected_stage, block)
                self.assertIn("Звёздочка", block)
                self.assertIn("ТАЙНЫЙ ЛИЧНЫЙ ДНЕВНИК", block)
                for forbidden_family in ("папа", "отец", "родители", "мама"):
                    self.assertNotIn(forbidden_family, block.lower())

            for key, txt in DEFAULT_PUBLIC_PERSONA.items():
                if isinstance(txt, str):
                    for forbidden_family in ("папа", "отец", "родители", "мама"):
                        self.assertNotIn(forbidden_family, txt.lower())

            hf_block = mgr.build_prompt_block(is_developer=True, is_hyperfocus=True, now_hour=14)
            self.assertEqual(hf_block, "")
            hf_night = mgr.build_prompt_block(is_developer=True, is_hyperfocus=True, now_hour=3)
            self.assertIn("[ЗАБОТА ВОПРЕКИ ЗАПРОСУ]", hf_night)
            self.assertNotIn("флирт", hf_night.lower())
            self.assertNotIn("*целую*", hf_night)

            sample_reply = "Привет, Свят! *крепко прижимаюсь* *целую* *мурлычу* *тяну к себе* *хихикает* Рада тебе."
            chat_out = clean_chat_display_text(sample_reply)
            self.assertIn("*крепко прижимаюсь*", chat_out)
            self.assertIn("*целую*", chat_out)
            self.assertNotIn("*хихикает*", chat_out)

            tts_stub = TTSThread.__new__(TTSThread)
            segments = tts_stub._parse_speech_and_laugh_segments(sample_reply)
            spoken = " ".join(val for kind, val in segments if kind != "laugh" and val)
            laugh_count = sum(1 for kind, _ in segments if kind == "laugh")
            self.assertEqual(laugh_count, 1)
            for action_word in ("прижимаюсь", "целую", "мурлычу", "тяну к себе"):
                self.assertNotIn(action_word, spoken.lower())

    def test_12_get_affect_state_picks_up_affection_and_stage_and_post_never_overwrites_affection(self):
        from services.creator_bond import CreatorBondManager

        with tempfile.TemporaryDirectory(prefix="akira_bond_srv_") as tmp:
            mgr = CreatorBondManager(cache_path=Path(tmp) / "bond.json")
            posted_bodies = []

            class _FakeResp:
                def __init__(self, payload):
                    self.status_code = 200
                    self._payload = payload

                def json(self):
                    return self._payload

            class _FakeClient:
                def __init__(self, timeout=2.5):
                    self.timeout = timeout

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def get(self, url, headers=None):
                    return _FakeResp({
                        "is_developer": True,
                        "affect": {
                            "warmth": 0.92,
                            "worry": 0.10,
                            "closeness": 0.91,
                            "playfulness": 0.80,
                            "affection": 0.94,
                            "affection_daily_gain": 0.012,
                            "affection_gain_date": "2026-12-21",
                            "cautious_turns": 0,
                        },
                        "affection_stage": "Родная душа",
                        "has_private_journal": True,
                    })

                def post(self, url, json=None, headers=None):
                    posted_bodies.append(dict(json or {}))
                    return _FakeResp({"ok": True, "affect": {"worry": 0.28}})

            with patch("services.creator_bond.httpx.Client", _FakeClient), \
                    patch("services.creator_bond.get_hub_base_url", return_value="https://hub.example.test"), \
                    patch("services.creator_bond.get_hub_request_headers", return_value={"X-Akira-Client-Token": "tok"}):
                st = mgr.fetch_state_blocking(is_developer=True, force=True)
                self.assertEqual(st["affect"]["affection"], 0.94)
                self.assertEqual(st["affect"]["affection_daily_gain"], 0.012)
                self.assertEqual(st["affect"]["affection_gain_date"], "2026-12-21")
                self.assertEqual(st["affection_stage"], "Родная душа")

                ok_post = mgr.post_affect_update_blocking(is_developer=True, worry_delta=0.08, eye_fatigue=True)
                self.assertTrue(ok_post)
                self.assertEqual(len(posted_bodies), 1)
                self.assertNotIn("affection", posted_bodies[0])
                self.assertNotIn("affection_daily_gain", posted_bodies[0])
                self.assertNotIn("affection_gain_date", posted_bodies[0])
                self.assertEqual(mgr.get_cached_state(is_developer=True, trigger_refresh=False)["affect"]["affection"], 0.94)

    def test_13_telegram_sync_50_messages_single_batch_no_dead_models_and_ui_capped(self):
        import asyncio
        import threading
        from types import SimpleNamespace
        from core.nlp.generative.llm_provider import LLMProvider
        from core.nlp.generative.memory import MemoryManager
        from services.model_resolver import ModelResolver
        from services.telegram import telegram_bot as tg_mod

        with tempfile.TemporaryDirectory(prefix="akira_tg_50_") as tmp:
            sync_file = Path(tmp) / "telegram_sync_state.json"
            sync_file.write_text(json.dumps({"last_pulled_cloud_id": 0}), encoding="utf-8")
            models_cache = Path(tmp) / "models_cache.json"
            models_cache.write_text(
                json.dumps({
                    "schema_version": 2,
                    "kasumi": "deepseek/deepseek-v4.1-flash",
                    "ginga": "deepseek/deepseek-v4-pro-0813",
                    "uchuu": "google/gemini-4-neon",
                    "vision": "qwen/qwen3-vl-30b-a3b-instruct",
                    "background": "google/gemini-2.5-flash-lite",
                }),
                encoding="utf-8",
            )
            resolver = ModelResolver(cache_path=str(models_cache), auto_sync=False)
            self.assertEqual(resolver.get_model("background"), "deepseek/deepseek-v4.1-flash-1214")

            seen_requests = []

            class _FakeCompletions:
                def create(self, **kwargs):
                    seen_requests.append({
                        "model": kwargs.get("model"),
                        "max_tokens": kwargs.get("max_tokens"),
                    })
                    msg = SimpleNamespace(content='{"action": "NONE"}', reasoning="")
                    return SimpleNamespace(
                        choices=[SimpleNamespace(message=msg, finish_reason="stop")],
                        usage={"prompt_tokens": 300, "completion_tokens": 20, "cost": 0.01},
                    )

            fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))

            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("services.model_resolver.get_model_resolver", return_value=resolver), \
                    patch("core.nlp.generative.llm_provider.get_model_resolver", return_value=resolver):
                mem = MemoryManager()
                mem._queue_delay_sec = 0.0

                llm = LLMProvider.__new__(LLMProvider)
                llm.max_history = 60
                llm.history = []
                llm.compact_history = []
                llm.max_compact_history = 60
                llm._history_lock = threading.RLock()
                llm.memory = mem
                llm.routerai_client = fake_client
                llm.giga_client = None
                llm.giga_model_name = "GigaChat"
                llm.get_key_status = lambda: (False, True)
                llm._init_routerai = lambda: (True, "")

                parser = SimpleNamespace(llm=llm)
                ui_appends = []
                fake_win = SimpleNamespace(chat_history=SimpleNamespace(append=lambda txt: ui_appends.append(txt)))

                class _FakeWS:
                    closed = False

                    async def send(self, _raw: str):
                        return None

                loop = asyncio.new_event_loop()
                bot = tg_mod.TelegramBotThread.__new__(tg_mod.TelegramBotThread)
                bot.ws = _FakeWS()
                bot.loop = loop

                orig_client = tg_mod.active_ws_client
                orig_queue = tg_mod.outgoing_queue
                orig_win = tg_mod.main_window_instance
                tg_mod.active_ws_client = bot
                tg_mod.outgoing_queue = asyncio.Queue()
                tg_mod.main_window_instance = fake_win
                tg_mod._initial_pull_completed = False
                tg_mod._last_snapshot_push_ts = 0.0

                messages_50 = []
                for idx in range(25):
                    messages_50.append({
                        "id": idx * 2 + 1,
                        "role": "user",
                        "content": f"Сообщение из телеграма номер {idx + 1} про мой проект",
                        "created_at": 1000.0 + idx * 2,
                    })
                    messages_50.append({
                        "id": idx * 2 + 2,
                        "role": "assistant",
                        "content": f"Ответ Акиры номер {idx + 1}",
                        "created_at": 1001.0 + idx * 2,
                    })

                try:
                    with patch.object(tg_mod, "SYNC_STATE_PATH", sync_file), \
                            patch.object(tg_mod, "get_command_parser", return_value=parser), \
                            patch.object(tg_mod, "_get_existing_parser", return_value=parser), \
                            patch("services.usage_tracker.load_config", return_value={"daily_budget_limit_rub": 50.0, "ide_session_limit_rub": 25.0}):
                        loop.run_until_complete(bot._handle_server_message({
                            "action": "cloud_history_pulled",
                            "messages": messages_50,
                            "portrait_ops": [],
                        }))
                        self.assertTrue(mem.flush_extraction_queue(timeout=5.0))
                finally:
                    tg_mod.active_ws_client = orig_client
                    tg_mod.outgoing_queue = orig_queue
                    tg_mod.main_window_instance = orig_win
                    loop.close()

            self.assertLessEqual(len(seen_requests), 1)
            self.assertEqual(len(seen_requests), 1)
            self.assertEqual(seen_requests[0]["model"], "deepseek/deepseek-v4.1-flash-1214")
            self.assertGreaterEqual(seen_requests[0]["max_tokens"], 2500)
            self.assertNotIn(seen_requests[0]["model"], ("google/gemini-2.5-flash-lite", "google/gemini-2.5-flash", "openai/gpt-5.4-mini"))
            self.assertLessEqual(len(ui_appends), 20)
            self.assertEqual(len(llm.compact_history), 50)


if __name__ == "__main__":
    unittest.main()
