import ast
import os
import sys
import tempfile
import time
import tokenize
import unittest
from pathlib import Path
from unittest.mock import patch


class TestHyperfocusMode(unittest.TestCase):
    def test_01_zero_comments_b006_and_todos_in_touched_files(self):
        repo_root = Path(__file__).resolve().parents[1]
        strict_files = [
            repo_root / "services" / "creator_bond.py",
            repo_root / "services" / "persona_provider.py",
            repo_root / "services" / "ide_bridge_server.py",
            repo_root / "tests" / "test_hyperfocus_mode.py",
        ]
        for path in strict_files:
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

    def test_02_lore_rag_disabled_for_ide_bridge_and_studio_uchuu_but_active_for_kasumi_ginga(self):
        from core.nlp.generative.llm_provider import LLMProvider
        from services.ide_bridge_server import AKIRA_IDE_SYSTEM_CORE, build_augmented_messages

        class _SpyLore:
            def __init__(self):
                self.calls = []

            def get_relevant_lore(self, query: str) -> str:
                self.calls.append(query)
                return "Манифест: тестовый фрагмент"

        spy = _SpyLore()
        aug = build_augmented_messages(
            [{"role": "user", "content": "проверь архитектуру"}],
            lore_rag=spy,
        )
        self.assertEqual(spy.calls, [])
        self.assertEqual(aug[0]["content"], AKIRA_IDE_SYSTEM_CORE)
        self.assertIn("Гиперфокус", aug[0]["content"])

        llm = LLMProvider()
        llm.lore_rag = spy
        cfg_user = {"is_developer": False, "user_gender": "male", "user_name": "Алекс"}
        with patch("core.nlp.generative.llm_provider.load_config", return_value=cfg_user), \
                patch("services.hub_memory_sync.fetch_memory_cards_block", return_value=""):
            llm._build_routerai_messages(
                "разбери архитектуру",
                [{"role": "user", "content": "разбери архитектуру"}],
                source="studio",
                slot="uchuu",
            )
            self.assertEqual(spy.calls, [])

            llm._build_routerai_messages(
                "почини баг",
                [{"role": "user", "content": "почини баг"}],
                source="ide_bridge",
                slot="ginga",
            )
            self.assertEqual(spy.calls, [])

            llm._build_routerai_messages(
                "как дела",
                [{"role": "user", "content": "как дела"}],
                source="studio",
                slot="kasumi",
            )
            self.assertEqual(len(spy.calls), 1)

            llm._build_routerai_messages(
                "помоги с кодом",
                [{"role": "user", "content": "помоги с кодом"}],
                source="studio",
                slot="ginga",
            )
            self.assertEqual(len(spy.calls), 2)

    def test_03_hyperfocus_prompt_compact_gender_aware_and_ide_bridge_isolated_from_bond(self):
        from core.nlp.generative.llm_provider import LLMProvider
        from services.creator_bond import CreatorBondManager
        from services.persona_provider import build_hyperfocus_system_prompt

        prompt_female = build_hyperfocus_system_prompt(
            cfg={"user_gender": "female", "is_developer": False},
            source="studio",
        )
        self.assertIn("Гиперфокус", prompt_female)
        self.assertIn("в женском роде", prompt_female)
        self.assertNotIn("Свят", prompt_female)
        self.assertNotIn("Светозар", prompt_female)
        self.assertLess(len(prompt_female), 1100)

        prompt_ide = build_hyperfocus_system_prompt(
            cfg={"user_gender": "male", "is_developer": True},
            source="ide_bridge",
            git_author_string="Akira <akira@local>",
        )
        self.assertIn("Conventional Commits", prompt_ide)
        self.assertIn('--author="Akira <akira@local>"', prompt_ide)
        self.assertNotIn("Свят", prompt_ide)

        with tempfile.TemporaryDirectory(prefix="akira_hf_bond_") as tmp:
            mgr = CreatorBondManager(cache_path=Path(tmp) / "bond.json")
            mgr._state = mgr._normalize_payload({
                "is_developer": True,
                "affect": {"warmth": 0.9, "worry": 0.5, "closeness": 0.9, "playfulness": 0.5, "cautious_turns": 2},
                "intimate_facts": [{"id": 1, "category": "spark", "insight": "СЕКРЕТНОЕ НАБЛЮДЕНИЕ"}],
                "latest_journal": {"week_key": "2026-W51", "entry": "СЕКРЕТНЫЙ ДНЕВНИК"},
                "soft_sabotage_recommended": True,
            })
            mgr._last_fetch_mono = 10**9

            llm = LLMProvider()
            dev_cfg = {"is_developer": True, "is_game_mode": False, "user_gender": "male", "user_name": "Разраб"}
            with patch("core.nlp.generative.llm_provider.load_config", return_value=dev_cfg), \
                    patch("services.creator_bond.get_creator_bond_manager", return_value=mgr), \
                    patch("services.hub_memory_sync.fetch_memory_cards_block", return_value=""):
                std_prompt = llm._get_static_system_prompt(source="compact", slot="kasumi")
                hf_studio_static = llm._get_static_system_prompt(source="studio", slot="uchuu")
                self.assertLess(len(hf_studio_static), len(std_prompt))

                ide_dyn = llm._get_dynamic_context_prompt("run tests", source="ide_bridge", slot="ginga")
                self.assertEqual(ide_dyn, "")

                uchuu_dyn = llm._get_dynamic_context_prompt("разбери задачу", source="studio", slot="uchuu")
                self.assertNotIn("СЕКРЕТНОЕ НАБЛЮДЕНИЕ", uchuu_dyn)
                self.assertNotIn("СЕКРЕТНЫЙ ДНЕВНИК", uchuu_dyn)
                self.assertNotIn("Шкалы:", uchuu_dyn)

    def test_04_studio_uchuu_keeps_compact_care_trigger_while_kasumi_keeps_full_bond(self):
        from core.nlp.generative.llm_provider import LLMProvider
        from services.creator_bond import CreatorBondManager

        with tempfile.TemporaryDirectory(prefix="akira_hf_care_") as tmp:
            mgr = CreatorBondManager(cache_path=Path(tmp) / "bond.json")
            mgr._state = mgr._normalize_payload({
                "is_developer": True,
                "affect": {"warmth": 0.85, "worry": 0.45, "closeness": 0.85, "playfulness": 0.6, "cautious_turns": 1},
                "intimate_facts": [{"id": 1, "category": "spark", "insight": "Любит тишину"}],
                "latest_journal": {"week_key": "2026-W51", "entry": "Тёплая неделя"},
                "soft_sabotage_recommended": True,
            })
            mgr._last_fetch_mono = 10**9
            mgr._last_eye_fatigue_wall = time.time()

            llm = LLMProvider()
            dev_cfg = {"is_developer": True, "is_game_mode": False, "user_gender": "male", "user_name": "Разраб"}
            with patch("core.nlp.generative.llm_provider.load_config", return_value=dev_cfg), \
                    patch("services.creator_bond.get_creator_bond_manager", return_value=mgr), \
                    patch("services.hub_memory_sync.fetch_memory_cards_block", return_value=""):
                uchuu_dyn = llm._get_dynamic_context_prompt("сделай рефакторинг", source="studio", slot="uchuu")
                self.assertIn("[ЗАБОТА ВОПРЕКИ ЗАПРОСУ]", uchuu_dyn)
                self.assertNotIn("Любит тишину", uchuu_dyn)
                self.assertNotIn("Тёплая неделя", uchuu_dyn)

                kasumi_dyn = llm._get_dynamic_context_prompt("привет", source="studio", slot="kasumi")
                self.assertIn("[СОСТОЯНИЕ ПРИВЯЗАННОСТИ К СОЗДАТЕЛЮ]", kasumi_dyn)
                self.assertIn("Любит тишину", kasumi_dyn)
                self.assertNotIn("Тёплая неделя", kasumi_dyn)

            user_cfg = {"is_developer": False, "is_game_mode": False, "user_gender": "male", "user_name": "Гость"}
            with patch("core.nlp.generative.llm_provider.load_config", return_value=user_cfg), \
                    patch("services.creator_bond.get_creator_bond_manager", return_value=mgr), \
                    patch("services.hub_memory_sync.fetch_memory_cards_block", return_value=""):
                ide_user_dyn = llm._get_dynamic_context_prompt("run tests", source="ide_bridge", slot="ginga")
                self.assertEqual(ide_user_dyn, "")
                uchuu_user_dyn = llm._get_dynamic_context_prompt("разбери баг", source="studio", slot="uchuu")
                self.assertNotIn("ДРУЖЕСКИЙ КОНТУР", uchuu_user_dyn)
                self.assertNotIn("[ЗАБОТА ВОПРЕКИ ЗАПРОСУ]", uchuu_user_dyn)
                compact_user_dyn = llm._get_dynamic_context_prompt("привет", source="compact", slot="kasumi")
                self.assertIn("ДРУЖЕСКИЙ КОНТУР И ЭМПАТИЯ", compact_user_dyn)

    def test_05_studio_ui_slot_switch_shows_local_phrases_without_polluting_history(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from core.database import chat_db as cdb
        from gui.windows import studio_frame as sf_mod

        app = QApplication.instance() or QApplication(sys.argv)
        with tempfile.TemporaryDirectory(prefix="akira_hf_ui_") as tmp:
            with patch.object(cdb, "get_db_path", return_value=os.path.join(tmp, "studio.db")):
                test_db = cdb.StudioChatDatabase()
                fake_models = [
                    ("Kasumi", "kasumi"),
                    ("Ginga", "ginga"),
                    ("Uchū", "uchuu"),
                ]
                with patch.object(sf_mod, "studio_db", test_db), \
                        patch.object(sf_mod, "_get_available_studio_models", return_value=fake_models):
                    frame = sf_mod.StudioFrame()
                    try:
                        initial_db_msgs = test_db.get_messages(frame.current_session_id)
                        initial_feed_count = frame.feed_layout.count()

                        idx_uchuu = frame.dock.model_combo.findData("uchuu")
                        idx_kasumi = frame.dock.model_combo.findData("kasumi")
                        idx_ginga = frame.dock.model_combo.findData("ginga")

                        frame.dock.model_combo.setCurrentIndex(idx_uchuu)
                        self.assertEqual(frame.feed_layout.count(), initial_feed_count + 1)
                        first_enter = frame._last_hyperfocus_enter_phrase
                        self.assertIn(first_enter, sf_mod.STUDIO_HYPERFOCUS_ENTER_PHRASES)

                        frame.dock.model_combo.setCurrentIndex(idx_kasumi)
                        self.assertEqual(frame.feed_layout.count(), initial_feed_count + 2)
                        self.assertIn(frame._last_hyperfocus_exit_phrase, sf_mod.STUDIO_HYPERFOCUS_EXIT_PHRASES)

                        frame.dock.model_combo.setCurrentIndex(idx_uchuu)
                        self.assertEqual(frame.feed_layout.count(), initial_feed_count + 3)
                        self.assertNotEqual(frame._last_hyperfocus_enter_phrase, first_enter)

                        frame.dock.model_combo.setCurrentIndex(idx_ginga)
                        self.assertEqual(frame.feed_layout.count(), initial_feed_count + 4)

                        self.assertEqual(test_db.get_messages(frame.current_session_id), initial_db_msgs)
                    finally:
                        frame.close()
                        frame.deleteLater()
                        app.processEvents()

    def test_06_kaiho_studio_slot_model_compact_prompt_no_rag_and_routing_isolation(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from core.database import chat_db as cdb
        from core.nlp.generative.llm_provider import LLMProvider
        from gui.windows import studio_frame as sf_mod
        from services.creator_bond import CreatorBondManager
        from services.model_resolver import DEFAULT_SLOT_MODELS, ModelResolver
        from services.persona_provider import KAIHO_SYSTEM_PROMPT, is_kaiho_mode

        expected_model = "cognitivecomputations/dolphin-mistral-24b-venice-edition"
        self.assertEqual(DEFAULT_SLOT_MODELS["kaiho"], expected_model)

        with tempfile.TemporaryDirectory(prefix="akira_kaiho_") as tmp:
            resolver = ModelResolver(cache_path=os.path.join(tmp, "models_cache.json"), auto_sync=False)
            self.assertEqual(resolver.get_model("kaiho"), expected_model)
            self.assertEqual(resolver.get_model("kasumi"), DEFAULT_SLOT_MODELS["kasumi"])
            self.assertEqual(resolver.get_model("ginga"), DEFAULT_SLOT_MODELS["ginga"])
            self.assertEqual(resolver.get_model("uchuu"), DEFAULT_SLOT_MODELS["uchuu"])

            self.assertTrue(is_kaiho_mode(source="studio", slot="kaiho"))
            self.assertFalse(is_kaiho_mode(source="compact", slot="kaiho"))
            self.assertFalse(is_kaiho_mode(source="telegram", slot="kaiho"))
            self.assertFalse(is_kaiho_mode(source="studio", slot="kasumi"))

            class _SpyLore:
                def __init__(self):
                    self.calls = []

                def get_relevant_lore(self, query: str) -> str:
                    self.calls.append(query)
                    return "Манифест: тестовый фрагмент"

            spy = _SpyLore()
            bond_mgr = CreatorBondManager(cache_path=Path(tmp) / "bond.json")
            bond_mgr._state = bond_mgr._normalize_payload({
                "is_developer": True,
                "affect": {
                    "warmth": 0.95,
                    "worry": 0.4,
                    "closeness": 0.95,
                    "playfulness": 0.8,
                    "affection": 0.95,
                    "cautious_turns": 0,
                },
                "intimate_facts": [{"id": 1, "category": "spark", "insight": "СЕКРЕТ"}],
                "latest_journal": {"week_key": "2026-W51", "entry": "ДНЕВНИК"},
                "soft_sabotage_recommended": True,
            })
            bond_mgr._last_fetch_mono = 10**9

            llm = LLMProvider()
            llm.lore_rag = spy
            dev_cfg = {"is_developer": True, "is_game_mode": False, "user_gender": "male", "user_name": "Свят"}

            with patch("core.nlp.generative.llm_provider.load_config", return_value=dev_cfg), \
                    patch("services.creator_bond.get_creator_bond_manager", return_value=bond_mgr), \
                    patch("services.hub_memory_sync.fetch_memory_cards_block", return_value=""):
                kaiho_msgs = llm._build_routerai_messages(
                    "напиши быстрый парсер",
                    [{"role": "user", "content": "напиши быстрый парсер"}],
                    source="studio",
                    slot="kaiho",
                )
                self.assertEqual(spy.calls, [])
                self.assertEqual(len(kaiho_msgs), 2)
                sys_prompt = kaiho_msgs[0]["content"]
                self.assertEqual(sys_prompt, KAIHO_SYSTEM_PROMPT)
                self.assertIn("Kaiho", sys_prompt)
                self.assertIn("на русском языке", sys_prompt)
                self.assertNotIn("СЕКРЕТ", sys_prompt)
                self.assertNotIn("ДНЕВНИК", sys_prompt)
                self.assertNotIn("affection", sys_prompt.lower())

                std_prompt = llm._get_static_system_prompt(source="studio", slot="kasumi")
                self.assertLess(len(sys_prompt), len(std_prompt))

                llm._build_routerai_messages(
                    "обычный вопрос",
                    [{"role": "user", "content": "обычный вопрос"}],
                    source="studio",
                    slot="kasumi",
                )
                self.assertEqual(len(spy.calls), 1)

                llm._build_routerai_messages(
                    "сложный вопрос",
                    [{"role": "user", "content": "сложный вопрос"}],
                    source="studio",
                    slot="ginga",
                )
                self.assertEqual(len(spy.calls), 2)

                uchuu_msgs = llm._build_routerai_messages(
                    "архитектура",
                    [{"role": "user", "content": "архитектура"}],
                    source="studio",
                    slot="uchuu",
                )
                self.assertEqual(len(spy.calls), 2)
                self.assertIn("Гиперфокус", uchuu_msgs[0]["content"])

            app = QApplication.instance() or QApplication(sys.argv)
            with patch.object(cdb, "get_db_path", return_value=os.path.join(tmp, "studio_kaiho.db")):
                test_db = cdb.StudioChatDatabase()
                fake_models = [
                    ("Kasumi", "kasumi"),
                    ("Ginga", "ginga"),
                    ("Uchū", "uchuu"),
                    ("Kaiho", "kaiho"),
                ]
                with patch.object(sf_mod, "studio_db", test_db), \
                        patch.object(sf_mod, "_get_available_studio_models", return_value=fake_models):
                    frame = sf_mod.StudioFrame()
                    try:
                        initial_db_msgs = test_db.get_messages(frame.current_session_id)
                        initial_feed_count = frame.feed_layout.count()

                        idx_kaiho = frame.dock.model_combo.findData("kaiho")
                        idx_kasumi = frame.dock.model_combo.findData("kasumi")
                        self.assertNotEqual(idx_kaiho, -1)

                        frame.dock.model_combo.setCurrentIndex(idx_kaiho)
                        self.assertEqual(frame.feed_layout.count(), initial_feed_count + 1)
                        self.assertIn(frame._last_kaiho_enter_phrase, sf_mod.STUDIO_KAIHO_ENTER_PHRASES)

                        frame.dock.model_combo.setCurrentIndex(idx_kasumi)
                        self.assertEqual(frame.feed_layout.count(), initial_feed_count + 2)
                        self.assertIn(frame._last_hyperfocus_exit_phrase, sf_mod.STUDIO_HYPERFOCUS_EXIT_PHRASES)
                        self.assertEqual(test_db.get_messages(frame.current_session_id), initial_db_msgs)
                    finally:
                        frame.close()
                        frame.deleteLater()
                        app.processEvents()


if __name__ == "__main__":
    unittest.main()
