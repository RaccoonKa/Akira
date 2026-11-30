import io
import json
import os
import sqlite3
import sys
import tempfile
import textwrap
import time
import tokenize
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestStage13EpisodicAndFtsMemory(unittest.TestCase):
    def test_01_no_hash_comments_in_all_stage13_blocks(self):
        for rel in (
            "core/nlp/generative/memory.py",
            "core/database/chat_db.py",
            "tests/test_stage13_episodic_and_fts_memory.py",
        ):
            src = (ROOT_DIR / rel).read_text(encoding="utf-8")
            comments = [t for t in tokenize.generate_tokens(io.StringIO(src).readline) if t.type == tokenize.COMMENT]
            self.assertEqual(comments, [], f"Found comments in {rel}: {comments}")

        llm_src = (ROOT_DIR / "core" / "nlp" / "generative" / "llm_provider.py").read_text(encoding="utf-8")
        s_llm = llm_src.index("    STUDIO_ARCHIVE_TRIGGERS")
        e_llm = llm_src.index("    def _ask_gigachat")
        trig_block = llm_src[s_llm:llm_src.index("    def _get_active_system_prompt")]
        trig_tokens = list(tokenize.generate_tokens(io.StringIO(textwrap.dedent(trig_block)).readline))
        self.assertEqual([t for t in trig_tokens if t.type == tokenize.COMMENT], [])

        tail_prompt = llm_src[llm_src.index("        memory_ctx = self.memory.get_memory_context()"):e_llm]
        tail_tokens = list(tokenize.generate_tokens(io.StringIO(textwrap.dedent(tail_prompt)).readline))
        self.assertEqual([t for t in tail_tokens if t.type == tokenize.COMMENT], [])

        win_src = (ROOT_DIR / "gui" / "windows" / "settings_window.py").read_text(encoding="utf-8")
        s_win = win_src.index("    def _get_memory_manager")
        e_win = win_src.index("    def _copy_ide_bridge_url")
        win_tokens = list(tokenize.generate_tokens(io.StringIO(textwrap.dedent(win_src[s_win:e_win])).readline))
        self.assertEqual([t for t in win_tokens if t.type == tokenize.COMMENT], [])

    def test_02_v2_to_v3_migration_and_backward_compatibility(self):
        from core.nlp.generative.memory import MEMORY_VERSION, MemoryManager

        with tempfile.TemporaryDirectory(prefix="akira_mem_v3_mig_") as tmp:
            mem_dir = Path(tmp) / "memory"
            mem_dir.mkdir(parents=True)
            mem_file = mem_dir / "user_memory.json"
            v2_payload = {
                "version": 2,
                "portrait_summary": "Светозар разрабатывает Акиру на Python.",
                "categories": {
                    "identity": ["Пользователя зовут Светозар"],
                    "tech_and_projects": ["Пишет проект Акира на Python"],
                    "preferences_and_style": [],
                    "goals_and_context": [],
                    "relationship_with_akira": [],
                },
            }
            mem_file.write_text(json.dumps(v2_payload, ensure_ascii=False), encoding="utf-8")

            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))):
                mm = MemoryManager()

            snap = mm.get_portrait_snapshot()
            self.assertEqual(snap["version"], MEMORY_VERSION)
            self.assertEqual(snap["portrait_summary"], "Светозар разрабатывает Акиру на Python.")
            self.assertEqual(snap["open_loops"], [])
            self.assertEqual(snap["chronicle"], [])
            self.assertIn("Пользователя зовут Светозар", mm.facts)

            saved = json.loads(mem_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["version"], 3)
            self.assertIn("open_loops", saved)
            self.assertIn("chronicle", saved)

    def test_03_open_loops_ttl_cooldown_no_sync_on_remind_and_close(self):
        from core.nlp.generative.memory import MemoryManager, OPEN_LOOP_REMIND_COOLDOWN_SECONDS

        with tempfile.TemporaryDirectory(prefix="akira_mem_loops_") as tmp:
            sync_calls: list[str] = []
            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("core.nlp.generative.memory._notify_telegram_memory_sync", side_effect=lambda: sync_calls.append("sync")):
                mm = MemoryManager()

                for i in range(12):
                    mm.add_open_loop(f"Уникальная задача номер {i}", ttl_hours=72, push_sync=False)
                self.assertEqual(len(mm.get_active_open_loops()), 10)

                expired_payload = json.loads((Path(tmp) / "memory" / "user_memory.json").read_text(encoding="utf-8"))
                expired_payload["open_loops"].append({
                    "id": "old001",
                    "topic": "Просроченное дело",
                    "context": "",
                    "created_at": time.time() - 500000,
                    "expires_at": time.time() - 10,
                    "last_reminded_at": 0.0,
                    "status": "open",
                })
                (Path(tmp) / "memory" / "user_memory.json").write_text(json.dumps(expired_payload, ensure_ascii=False), encoding="utf-8")
                mm.reload()
                topics_after_prune = [x["topic"] for x in mm.get_active_open_loops()]
                self.assertNotIn("Просроченное дело", topics_after_prune)

                mm.clear_memory()
                sync_calls.clear()

                mm.add_open_loop("Сдача лабы по матану", ttl_hours=72, push_sync=True)
                self.assertEqual(len(sync_calls), 1)

                ctx1 = mm.get_memory_context()
                self.assertIn("OPEN LOOPS", ctx1)
                self.assertIn("Сдача лабы по матану", ctx1)
                self.assertEqual(len(sync_calls), 1)

                disk_after_remind = json.loads((Path(tmp) / "memory" / "user_memory.json").read_text(encoding="utf-8"))
                self.assertGreater(disk_after_remind["open_loops"][0]["last_reminded_at"], 0.0)

                ctx2 = mm.get_memory_context()
                self.assertNotIn("OPEN LOOPS", ctx2)

                with mm.lock:
                    mm._open_loops[0]["last_reminded_at"] = time.time() - OPEN_LOOP_REMIND_COOLDOWN_SECONDS - 5
                    mm._save_portrait_unlocked()
                ctx3 = mm.get_memory_context()
                self.assertIn("Сдача лабы по матану", ctx3)

                class _FakeCompletions:
                    @staticmethod
                    def create(model, messages, temperature=0.2, max_tokens=420):
                        payload = json.dumps({
                            "action": "NONE",
                            "category": "goals_and_context",
                            "old_item": "",
                            "new_item": "",
                            "portrait_summary": "",
                            "open_loop": {"action": "CLOSE", "topic": "лаба по матану", "ttl_hours": 72},
                            "chronicle_entry": "Пользователь успешно сдал лабораторную работу по матану",
                        }, ensure_ascii=False)

                        class _Msg:
                            content = f"```json\n{payload}\n```"
                            reasoning = ""

                        class _Choice:
                            message = _Msg()

                        class _Resp:
                            choices = [_Choice()]

                        return _Resp()

                class _FakeChat:
                    completions = _FakeCompletions()

                class _FakeClient:
                    chat = _FakeChat()

                mm._extract_worker(_FakeClient(), "deepseek/deepseek-v4.1-flash", "Я наконец сдал лабу по матану!", "Поздравляю!")
                self.assertEqual(mm.get_active_open_loops(), [])
                snap = mm.get_portrait_snapshot()
                self.assertTrue(any(x["status"] == "closed" for x in snap["open_loops"]))
                self.assertTrue(any("матану" in e for d in snap["chronicle"] for e in d["entries"]))
                self.assertGreaterEqual(len(sync_calls), 2)

    def test_04_chronicle_limits_and_summary_max_chars_2000(self):
        from core.nlp.generative.memory import MemoryManager

        with tempfile.TemporaryDirectory(prefix="akira_mem_chron_") as tmp:
            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("core.nlp.generative.memory._notify_telegram_memory_sync"):
                mm = MemoryManager()
                for day_idx in range(25):
                    date_str = f"2026-11-{day_idx + 1:02d}"
                    mm.add_chronicle_entry(f"Событие дня {day_idx + 1}", date_str=date_str, push_sync=False)
                for idx in range(9):
                    mm.add_chronicle_entry(f"Лишнее событие {idx}", date_str="2026-11-25", push_sync=False)

                snap = mm.get_portrait_snapshot()
                self.assertEqual(len(snap["chronicle"]), 21)
                self.assertEqual(snap["chronicle"][0]["date"], "2026-11-05")
                self.assertEqual(snap["chronicle"][-1]["date"], "2026-11-25")
                self.assertEqual(len(snap["chronicle"][-1]["entries"]), 6)

                for i in range(12):
                    mm.add_fact(f"Очень длинный тестовый факт о технологиях и разработке программного обеспечения #{i} " + ("x" * 70), category="tech_and_projects", push_sync=False)
                mm.add_open_loop("Подготовить релиз новой версии Акиры", push_sync=False)

                summary = mm.get_memory_summary(max_chars=2000)
                self.assertLessEqual(len(summary), 2000)
                self.assertIn("Незакрытые дела:", summary)
                self.assertIn("Хроника:", summary)

    def test_05_studio_fts5_backfill_safe_search_resequence_and_llm_injection(self):
        from core.database.chat_db import StudioChatDatabase
        from core.nlp.generative.llm_provider import LLMProvider

        with tempfile.TemporaryDirectory(prefix="akira_fts_db_") as tmp:
            db_path = Path(tmp) / "studio_chats.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute("""
                CREATE TABLE sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    model TEXT NOT NULL DEFAULT 'hikari',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    attached_file TEXT,
                    emotion TEXT DEFAULT 'neutral',
                    created_at TEXT NOT NULL
                )
            """)
            conn.execute(
                "INSERT INTO sessions (id, title, model, created_at, updated_at) VALUES (2, 'Настройка VPS и SSH', 'ginga', '2026-11-28 10:00:00', '2026-11-28 10:05:00')"
            )
            conn.execute(
                "INSERT INTO messages (session_id, role, content, created_at) VALUES (2, 'assistant', 'Для деплоя akira_hub использовали порт 8443 и ключ ssh на сервере VPS.', '2026-11-28 10:05:00')"
            )
            conn.commit()
            conn.close()

            StudioChatDatabase.clear_instances()
            db = StudioChatDatabase(str(db_path))

            self.assertEqual(db.search_studio_history("Акира, вспомни пожалуйста!", limit=4), [])

            hits_rus = db.search_studio_history('Акира, вспомни про "сервер" - (деплой)? порт: 8443!', limit=4)
            self.assertGreaterEqual(len(hits_rus), 1)
            self.assertEqual(hits_rus[0]["thread_title"], "Настройка VPS и SSH")
            self.assertIn("8443", hits_rus[0]["snippet"])

            hits_short = db.search_studio_history("какой ssh?", limit=4)
            self.assertGreaterEqual(len(hits_short), 1)
            self.assertIn("ssh", hits_short[0]["snippet"].lower())

            sid2 = db.create_session("Временная ветка", model="kasumi")
            db.add_message(sid2, "user", "Временное тестовое сообщение по docker")
            db.update_session_title(1, "Обновлённый VPS туннель")
            db.delete_session(sid2)

            chk = sqlite3.connect(str(db_path))
            fts_rows = chk.execute("SELECT session_id, thread_title FROM studio_messages_fts").fetchall()
            chk.close()
            self.assertEqual(len(fts_rows), 1)
            self.assertEqual(fts_rows[0][0], 1)
            self.assertEqual(fts_rows[0][1], "Обновлённый VPS туннель")

            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("core.database.chat_db.studio_db", db):
                llm = LLMProvider()
                llm.active_model = "hikari"
                captured_messages: list[list[dict]] = []

                def _fake_ask_gigachat(messages):
                    captured_messages.append(list(messages))
                    return "Мы поднимали его на порту 8443."

                with patch.object(llm, "_init_gigachat", return_value=(True, "")), \
                        patch.object(llm, "_ask_gigachat", side_effect=_fake_ask_gigachat), \
                        patch.object(llm.memory, "extract_facts_async"):
                    reply = llm.ask("Акира, вспомни какой порт мы делали для ssh?", source="telegram")

                self.assertIn("8443", reply)
                sys_prompt = captured_messages[0][0]["content"]
                self.assertIn("РЕЛЕВАНТНЫЕ ФРАГМЕНТЫ ИЗ ИСТОРИИ AKIRA STUDIO", sys_prompt)
                self.assertIn("Обновлённый VPS туннель", sys_prompt)
                self.assertIn("8443", sys_prompt)
                self.assertFalse(any("РЕЛЕВАНТНЫЕ ФРАГМЕНТЫ" in m["content"] for m in llm.compact_history))

            StudioChatDatabase.clear_instances()

    def test_06_settings_portrait_ui_shows_open_loops_and_chronicle(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication, QLabel, QMainWindow
        from core.nlp.generative.memory import MemoryManager
        from gui.windows.settings_window import SettingsFrame

        app = QApplication.instance() or QApplication(sys.argv)
        with tempfile.TemporaryDirectory(prefix="akira_mem_stage13_ui_") as tmp:
            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("core.nlp.generative.memory._notify_telegram_memory_sync"):
                mm = MemoryManager()
                loop_obj = mm.add_open_loop("Сдать курсач по БД", push_sync=False)
                mm.add_chronicle_entry("Запустила FTS5 поиск в Студии", date_str="2026-11-30", push_sync=False)

                host = QMainWindow()

                class _LLM:
                    memory = mm

                class _Parser:
                    llm = _LLM()

                host.command_parser = _Parser()
                panel = SettingsFrame(host)
                try:
                    panel.refresh_portrait_ui(reload_disk=True)
                    labels = [lbl.text() for lbl in panel.portrait_items_container.findChildren(QLabel)]
                    self.assertIn("НЕЗАКРЫТЫЕ ДЕЛА", labels)
                    self.assertIn("Сдать курсач по БД", labels)
                    self.assertIn("ХРОНИКА ПОСЛЕДНИХ ДНЕЙ", labels)

                    panel._on_close_open_loop(loop_obj["id"])
                    self.assertEqual(mm.get_active_open_loops(), [])
                finally:
                    panel.deleteLater()
                    host.deleteLater()
                    app.processEvents()


if __name__ == "__main__":
    unittest.main()
