import io
import json
import os
import sys
import tempfile
import textwrap
import tokenize
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestStage12UserPortraitMemory(unittest.TestCase):
    def test_01_no_hash_comments_in_memory_and_portrait_ui(self):
        for rel in ("core/nlp/generative/memory.py", "tests/test_stage12_user_portrait_memory.py"):
            src = (ROOT_DIR / rel).read_text(encoding="utf-8")
            comments = [t for t in tokenize.generate_tokens(io.StringIO(src).readline) if t.type == tokenize.COMMENT]
            self.assertEqual(comments, [], f"Found comments in {rel}: {comments}")

        win_src = (ROOT_DIR / "gui" / "windows" / "settings_window.py").read_text(encoding="utf-8")
        s1 = win_src.index("    def _get_memory_manager")
        e1 = win_src.index("    def _copy_ide_bridge_url")
        sub_tokens = list(tokenize.generate_tokens(io.StringIO(textwrap.dedent(win_src[s1:e1])).readline))
        self.assertEqual([t for t in sub_tokens if t.type == tokenize.COMMENT], [])

    def test_02_seamless_migration_from_legacy_facts_format(self):
        from core.nlp.generative.memory import MEMORY_VERSION, MemoryManager

        with tempfile.TemporaryDirectory(prefix="akira_mem_v2_mig_") as tmp:
            mem_dir = Path(tmp) / "memory"
            mem_dir.mkdir(parents=True)
            mem_file = mem_dir / "user_memory.json"
            legacy_payload = {
                "facts": [
                    "Пользователя зовут Светозар",
                    "Пишет на Python под Linux Mint",
                    "Любит крепкий кофе и синтвейв",
                    "Пользователь тепло любит Акиру и считает её своей любимой",
                    "Планирует отпуск в горах в июле",
                ]
            }
            mem_file.write_text(json.dumps(legacy_payload, ensure_ascii=False), encoding="utf-8")

            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))):
                mm = MemoryManager()

            snap = mm.get_portrait_snapshot()
            self.assertEqual(snap["version"], MEMORY_VERSION)
            self.assertTrue(snap["portrait_summary"])
            self.assertIn("Пользователя зовут Светозар", snap["categories"]["identity"])
            self.assertIn("Пишет на Python под Linux Mint", snap["categories"]["tech_and_projects"])
            self.assertIn("Любит крепкий кофе и синтвейв", snap["categories"]["preferences_and_style"])
            self.assertIn("Пользователь тепло любит Акиру и считает её своей любимой", snap["categories"]["relationship_with_akira"])
            self.assertIn("Планирует отпуск в горах в июле", snap["categories"]["goals_and_context"])
            self.assertEqual(len(mm.facts), 5)

            persisted = json.loads(mem_file.read_text(encoding="utf-8"))
            self.assertEqual(persisted["version"], MEMORY_VERSION)
            self.assertIn("categories", persisted)

    def test_03_extractor_fenced_json_add_update_remove_none_and_sync(self):
        from core.nlp.generative.memory import MemoryManager

        with tempfile.TemporaryDirectory(prefix="akira_mem_ext_") as tmp:
            sync_calls = []
            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("core.nlp.generative.memory._notify_telegram_memory_sync", side_effect=lambda: sync_calls.append("sync")):
                mm = MemoryManager()

                class _FakeResp:
                    def __init__(self, text: str):
                        class _Msg:
                            content = text
                            reasoning = ""

                        class _Choice:
                            message = _Msg()

                        self.choices = [_Choice()]

                responses = [
                    '```json\n{"action": "ADD", "category": "tech_and_projects", "old_item": "", "new_item": "Использует Windows 11", "portrait_summary": "Разработчик на Windows 11."}\n```',
                    'Вот ответ:\n{"action": "UPDATE", "category": "identity", "old_item": "  использует windows 11  ", "new_item": "Основная ОС — Linux Mint Cinnamon", "portrait_summary": "Разработчик перешёл на Linux Mint Cinnamon."}',
                    '{"action": "ADD", "category": "relationship_with_akira", "old_item": "", "new_item": "Пользователь тепло любит Акиру и считает её своей любимой", "portrait_summary": "Разработчик на Linux Mint Cinnamon, тепло относится к Акире."}',
                    '{"action": "NONE"}',
                    '{"action": "REMOVE", "category": "goals_and_context", "old_item": "основная ос — linux mint cinnamon", "new_item": "", "portrait_summary": "Пользователь тепло относится к Акире."}',
                ]

                class _FakeCompletions:
                    def create(self, **_kw):
                        return _FakeResp(responses.pop(0))

                class _FakeChat:
                    completions = _FakeCompletions()

                class _FakeClient:
                    chat = _FakeChat()

                client = _FakeClient()
                mm._extract_worker(client, "deepseek/deepseek-v4.1-flash", "Я работаю на винде 11", "Поняла!")
                self.assertIn("Использует Windows 11", mm.facts)

                mm._extract_worker(client, "deepseek/deepseek-v4.1-flash", "Я перешёл на Linux Mint", "Огонь!")
                self.assertNotIn("Использует Windows 11", mm.facts)
                self.assertIn("Основная ОС — Linux Mint Cinnamon", mm.facts)
                self.assertEqual(mm.get_portrait_snapshot()["categories"]["tech_and_projects"], [])

                mm._extract_worker(client, "deepseek/deepseek-v4.1-flash", "Моя любимая Аки!", "Мур!")
                rel = mm.get_portrait_snapshot()["categories"]["relationship_with_akira"]
                self.assertIn("Пользователь тепло любит Акиру и считает её своей любимой", rel)

                before_none = mm.get_portrait_snapshot()
                mm._extract_worker(client, "deepseek/deepseek-v4.1-flash", "Привет, как дела?", "Отлично!")
                self.assertEqual(mm.get_portrait_snapshot(), before_none)

                mm._extract_worker(client, "deepseek/deepseek-v4.1-flash", "Забудь про мою ОС", "Забыла!")
                self.assertNotIn("Основная ОС — Linux Mint Cinnamon", mm.facts)
                self.assertEqual(len(sync_calls), 4)

    def test_04_limits_context_formatting_and_compat_methods(self):
        from core.nlp.generative.memory import MAX_ITEMS_PER_CATEGORY, MAX_TOTAL_ITEMS, MemoryManager

        with tempfile.TemporaryDirectory(prefix="akira_mem_lim_") as tmp:
            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("core.nlp.generative.memory._notify_telegram_memory_sync"):
                mm = MemoryManager()
                for i in range(18):
                    mm.add_fact(f"Факт техники {i}: " + ("Z" * 120), category="tech_and_projects", push_sync=False)
                snap = mm.get_portrait_snapshot()
                self.assertEqual(len(snap["categories"]["tech_and_projects"]), MAX_ITEMS_PER_CATEGORY)
                self.assertLessEqual(len(mm.facts), MAX_TOTAL_ITEMS)

                ctx = mm.get_memory_context()
                self.assertIn("ПОРТРЕТ ПОЛЬЗОВАТЕЛЯ (РЕЗЮМЕ):", ctx)
                self.assertIn("[Технологии, железо и проекты]:", ctx)

                summary = mm.get_memory_summary(max_chars=2000)
                self.assertGreater(len(summary), 0)
                self.assertLessEqual(len(summary), 2000)

                mm.clear_memory()
                self.assertEqual(mm.facts, [])
                self.assertEqual(mm.get_memory_context(), "")
                self.assertEqual(mm.get_memory_summary(), "")

                mm.facts = ["Зовут Свят", "Пишет на Python"]
                self.assertEqual(len(mm.facts), 2)

    def test_05_settings_frame_portrait_card_reload_and_item_delete(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QMainWindow, QPushButton
        from core.nlp.generative.memory import MemoryManager
        from gui.windows.settings_window import SettingsFrame
        from services.model_resolver import ModelResolver
        from services.telegram import telegram_bot as tg_mod

        resolver = ModelResolver()
        self.assertTrue(resolver._cache_path.endswith(os.path.join("cache", "models_cache.json")))
        self.assertTrue(str(tg_mod.SYNC_STATE_PATH).endswith(os.path.join("telegram", "telegram_sync_state.json")))

        app = QApplication.instance() or QApplication(sys.argv)
        with tempfile.TemporaryDirectory(prefix="akira_mem_ui_") as tmp:
            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("core.nlp.generative.memory._notify_telegram_memory_sync"):
                mm = MemoryManager()
                mm.add_fact("Пишет Акиру на Python", category="tech_and_projects", push_sync=False)

                host = QMainWindow()

                class _LLM:
                    memory = mm

                class _Parser:
                    llm = _LLM()

                host.command_parser = _Parser()
                panel = SettingsFrame(host)
                try:
                    self.assertTrue(hasattr(panel, "card_portrait"))
                    self.assertTrue(hasattr(panel, "lbl_portrait_summary"))
                    self.assertIs(panel.cards[0], panel.card_user)
                    self.assertIs(panel.card_portrait, panel.card_user)
                    self.assertIs(panel.cards[1], panel.card_sys)
                    self.assertEqual(panel.card_user.header_lbl.text(), "ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ")
                    self.assertFalse(any(c.is_expanded for c in panel.cards))
                    self.assertFalse(hasattr(panel, "spotify_toggle"))
                    self.assertEqual(len(panel.integration_subgroups), 3)
                    self.assertTrue(hasattr(panel.theme_combo, "_popup_anim"))

                    panel.resize(344, 500)
                    panel.show()
                    panel.card_cloud.set_expanded(True)
                    panel.card_cloud.anim.stop()
                    panel.card_cloud._on_anim_finished()
                    for sub in panel.integration_subgroups:
                        self.assertTrue(hasattr(sub, "anim"))
                        sub.set_expanded(True)
                        sub.anim.stop()
                        sub._on_anim_finished()
                    app.processEvents()
                    self.assertLessEqual(panel.scroll.widget().width(), panel.scroll.viewport().width())

                    spoken = []
                    panel.speak_requested.connect(spoken.append)
                    panel.routerai_key = "sk-test"
                    with patch("gui.windows.settings_window.save_config"):
                        panel.face_rec_toggle.setChecked(True)
                        panel.eye_tracking_toggle.setChecked(True)
                        panel.gestures_toggle.setChecked(True)
                        panel.live_vision_toggle.setChecked(True)
                        panel.live_vision_ambient_toggle.setChecked(True)
                    self.assertIn("Встаю на защиту", spoken)
                    self.assertIn("Начинаю следить за твоими глазками", spoken)
                    self.assertIn("Показывай лапки", spoken)
                    self.assertIn("Показывай, что у тебя случилось", spoken)
                    self.assertIn("Слежу за обстановкой", spoken)

                    from gui.widgets.chat_widgets import ChatFrame
                    chat = ChatFrame()
                    try:
                        with patch("gui.widgets.chat_widgets.load_config", return_value={}), \
                             patch("gui.widgets.chat_widgets.get_api_key", side_effect=lambda k, cfg=None: "k" if k == "gigachat" else ""):
                            chat.refresh_model_selector()
                            self.assertTrue(chat.model_switch_btn.isHidden())
                        with patch("gui.widgets.chat_widgets.load_config", return_value={"chat_model": "hikari"}), \
                             patch("gui.widgets.chat_widgets.save_config"), \
                             patch("gui.widgets.chat_widgets.get_api_key", side_effect=lambda k, cfg=None: "k" if k in ("gigachat", "routerai") else ""):
                            chat.refresh_model_selector()
                            self.assertFalse(chat.model_switch_btn.isHidden())
                            self.assertEqual(chat.model_switch_btn.text(), "Hikari")
                            chat._toggle_chat_model()
                            self.assertEqual(chat.model_switch_btn.text(), "Kasumi")
                            self.assertEqual(chat.get_selected_chat_model(), "kasumi")
                    finally:
                        chat.deleteLater()

                    panel._set_music_service("spotify", save=False)
                    self.assertIn("29, 185, 84", panel.cell_spotify.styleSheet())
                    self.assertEqual(panel.cell_yandex_music.styleSheet(), "")
                    panel.set_theme("light")
                    self.assertIn("#189e48", panel.cell_spotify.styleSheet())
                    panel._set_music_service("yandex", save=False)
                    self.assertIn("#c99200", panel.cell_yandex_music.styleSheet())
                    self.assertEqual(panel.cell_spotify.styleSheet(), "")
                    panel.set_theme("dark")
                    self.assertIn("245, 197, 66", panel.cell_yandex_music.styleSheet())

                    panel.refresh_portrait_ui(reload_disk=True)
                    self.assertIn("Пишет Акиру на Python", panel.lbl_portrait_summary.text())
                    self.assertEqual(panel.portrait_items_layout.count(), 1)
                    del_btns = panel.portrait_items_container.findChildren(QPushButton, "PortraitDeleteBtn")
                    self.assertEqual(len(del_btns), 1)
                    self.assertEqual(del_btns[0].text(), "✕")

                    mm2 = MemoryManager()
                    mm2.add_fact("Живёт в Калининграде", category="identity", push_sync=False)
                    panel.showEvent(None)
                    self.assertEqual(panel.portrait_items_layout.count(), 2)

                    panel._on_delete_portrait_item("tech_and_projects", "Пишет Акиру на Python")
                    self.assertNotIn("Пишет Акиру на Python", mm.facts)
                    self.assertEqual(panel.portrait_items_layout.count(), 1)
                finally:
                    panel.deleteLater()
                    host.deleteLater()
                    app.processEvents()

    def test_06_apply_remote_portrait_ops_without_back_sync_and_thread_safe(self):
        import threading
        from core.nlp.generative.memory import MAX_ITEMS_PER_CATEGORY, MemoryManager

        with tempfile.TemporaryDirectory(prefix="akira_mem_remote_ops_") as tmp:
            sync_calls = []
            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("core.nlp.generative.memory._notify_telegram_memory_sync", side_effect=lambda: sync_calls.append("sync")):
                mm = MemoryManager()
                mm.add_fact("Работает на Windows 10", category="tech_and_projects", push_sync=False)
                mm.add_fact("Пьёт зелёный чай", category="preferences_and_style", push_sync=False)
                mm.set_portrait_summary("Работает на Windows 10. Пьёт зелёный чай.", push_sync=False)

                applied = mm.apply_remote_portrait_ops([
                    {
                        "id": 3,
                        "op": "remove",
                        "category": "preferences_and_style",
                        "text": "",
                        "old_text": "Пьёт зелёный чай",
                    },
                    {
                        "id": 1,
                        "op": "add",
                        "category": "IDENTITY",
                        "text": "живёт в Калининграде",
                        "old_text": "",
                    },
                    {
                        "id": 2,
                        "op": "update",
                        "category": "tech_and_projects",
                        "text": "Перешёл на Linux Mint Cinnamon",
                        "old_text": "Работает на Windows 10",
                    },
                    {
                        "id": 4,
                        "op": "add",
                        "category": "identity",
                        "text": "Живёт в Калининграде",
                        "old_text": "",
                    },
                ])

                self.assertEqual(applied, 3)
                self.assertEqual(sync_calls, [])

                snap = mm.get_portrait_snapshot()
                self.assertIn("Живёт в Калининграде", snap["categories"]["identity"])
                self.assertEqual(len(snap["categories"]["identity"]), 1)
                self.assertIn("Перешёл на Linux Mint Cinnamon", snap["categories"]["tech_and_projects"])
                self.assertNotIn("Работает на Windows 10", snap["categories"]["tech_and_projects"])
                self.assertNotIn("Пьёт зелёный чай", snap["categories"]["preferences_and_style"])
                self.assertNotIn("Windows 10", snap["portrait_summary"])
                self.assertNotIn("зелёный чай", snap["portrait_summary"])

                reloaded = MemoryManager()
                self.assertEqual(reloaded.get_portrait_snapshot()["categories"], snap["categories"])

                def _worker(idx: int):
                    ops = [
                        {
                            "id": 100 + idx * 10 + j,
                            "op": "add",
                            "category": "goals_and_context",
                            "text": f"Цель потока {idx}-{j}",
                            "old_text": "",
                        }
                        for j in range(6)
                    ]
                    mm.apply_remote_portrait_ops(ops)

                threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=5.0)

                self.assertEqual(sync_calls, [])
                final_snap = mm.get_portrait_snapshot()
                self.assertLessEqual(len(final_snap["categories"]["goals_and_context"]), MAX_ITEMS_PER_CATEGORY)


if __name__ == "__main__":
    unittest.main()
