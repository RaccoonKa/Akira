import asyncio
import io
import json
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


class TestStage11UnifiedMemorySync(unittest.TestCase):
    def test_01_no_hash_comments_in_new_unified_sync_blocks(self):
        test_src = Path(__file__).read_text(encoding="utf-8")
        self.assertEqual([t for t in tokenize.generate_tokens(io.StringIO(test_src).readline) if t.type == tokenize.COMMENT], [])

        bot_src = (ROOT_DIR / "services" / "telegram" / "telegram_bot.py").read_text(encoding="utf-8")
        s1 = bot_src.index("def _load_sync_state")
        e1 = bot_src.index("class DownloadWatcher")
        self.assertEqual([t for t in tokenize.generate_tokens(io.StringIO(bot_src[s1:e1]).readline) if t.type == tokenize.COMMENT], [])

        mem_src = (ROOT_DIR / "core" / "nlp" / "generative" / "memory.py").read_text(encoding="utf-8")
        sm = mem_src.index("    def get_memory_summary")
        em = mem_src.index("    def extract_facts_async")
        self.assertEqual([t for t in tokenize.generate_tokens(io.StringIO(textwrap.dedent(mem_src[sm:em])).readline) if t.type == tokenize.COMMENT], [])

        llm_src = (ROOT_DIR / "core" / "nlp" / "generative" / "llm_provider.py").read_text(encoding="utf-8")
        sl = llm_src.index("    def _record_compact_turn")
        el = llm_src.index("    def ask(")
        self.assertEqual([t for t in tokenize.generate_tokens(io.StringIO(textwrap.dedent(llm_src[sl:el])).readline) if t.type == tokenize.COMMENT], [])

    def test_02_memory_summary_studio_isolation_and_prefix_stripping(self):
        from core.nlp.generative.llm_provider import LLMProvider
        from core.nlp.generative.memory import MemoryManager

        with tempfile.TemporaryDirectory(prefix="akira_mem_sum_") as tmp:
            mem_file = Path(tmp) / "user_memory.json"
            mem = MemoryManager.__new__(MemoryManager)
            mem.memory_dir = tmp
            mem.memory_file = str(mem_file)
            import threading
            mem.lock = threading.Lock()
            mem.facts = [f"Факт номер {i}: " + ("A" * 180) for i in range(25)]

            summary = mem.get_memory_summary(max_chars=2000)
            self.assertGreater(len(summary), 0)
            self.assertLessEqual(len(summary), 2000)

            llm = LLMProvider.__new__(LLMProvider)
            llm.max_history = 20
            llm.history = []
            llm.compact_history = []
            llm.max_compact_history = 14
            llm._history_lock = threading.RLock()
            llm.memory = mem

            llm._record_compact_turn("Привет, Акира", "Привет! Как дела?", source="compact")
            llm._record_compact_turn("Огромный код Студии", "Ответ Студии с кодом", source="studio")
            llm._record_compact_turn("Проверка с телефона", "Отвечаю из Telegram!", source="telegram")

            snap = llm.export_compact_snapshot(max_messages=14, max_chars=1800)
            contents = [m["content"] for m in snap]
            self.assertNotIn("Огромный код Студии", contents)
            self.assertNotIn("Ответ Студии с кодом", contents)
            self.assertEqual(contents, [
                "Привет, Акира",
                "Привет! Как дела?",
                "Проверка с телефона",
                "Отвечаю из Telegram!",
            ])
            self.assertTrue(any(m["content"].startswith("[Telegram] ") for m in llm.compact_history))

    def test_03_pull_strictly_before_push_and_empty_pull_unlocks_push(self):
        from services.telegram import telegram_bot as tg_mod

        with tempfile.TemporaryDirectory(prefix="akira_pull_push_") as tmp:
            sync_file = Path(tmp) / "telegram_sync_state.json"
            sent = []

            class _FakeWS:
                closed = False

                async def send(self, raw_msg: str):
                    sent.append(json.loads(raw_msg))

            loop = asyncio.new_event_loop()
            bot = tg_mod.TelegramBotThread.__new__(tg_mod.TelegramBotThread)
            bot.ws = _FakeWS()
            bot.loop = loop

            orig_client = tg_mod.active_ws_client
            orig_queue = tg_mod.outgoing_queue
            tg_mod.active_ws_client = bot
            tg_mod.outgoing_queue = asyncio.Queue()
            tg_mod._initial_pull_completed = False
            tg_mod._last_snapshot_push_ts = 0.0

            async def _drain_send():
                while not tg_mod.outgoing_queue.empty():
                    sent.append(json.loads(tg_mod.outgoing_queue.get_nowait()))

            class _StubParser:
                class _LLM:
                    def export_compact_snapshot(self, **_kw):
                        return [{"role": "user", "content": "Привет с ПК"}]

                    class _Mem:
                        def get_memory_summary(self, **_kw):
                            return "- Пишет на Python"

                    memory = _Mem()

                llm = _LLM()

            try:
                with patch.object(tg_mod, "SYNC_STATE_PATH", sync_file), \
                        patch.object(tg_mod, "get_command_parser", return_value=_StubParser()), \
                        patch.object(tg_mod, "_get_existing_parser", return_value=_StubParser()):
                    blocked = tg_mod.push_context_snapshot_to_server(force=True)
                    self.assertFalse(blocked)
                    self.assertEqual(sent, [])

                    loop.run_until_complete(bot._handle_server_message({
                        "action": "cloud_history_pulled",
                        "messages": [],
                    }))
                    loop.run_until_complete(_drain_send())

                    self.assertTrue(tg_mod._initial_pull_completed)
                    actions = [m["action"] for m in sent]
                    self.assertEqual(actions, ["push_context_snapshot"])
                    self.assertEqual(sent[0]["messages"], [{"role": "user", "content": "Привет с ПК"}])
                    self.assertEqual(sent[0]["memory_summary"], "- Пишет на Python")
            finally:
                tg_mod.active_ws_client = orig_client
                tg_mod.outgoing_queue = orig_queue
                loop.close()

    def test_04_deduplication_by_last_pulled_cloud_id_ack_and_extract_facts(self):
        import threading
        from core.nlp.generative.llm_provider import LLMProvider
        from core.nlp.generative.memory import MemoryManager
        from services.telegram import telegram_bot as tg_mod

        with tempfile.TemporaryDirectory(prefix="akira_dedup_") as tmp:
            sync_file = Path(tmp) / "telegram_sync_state.json"
            sync_file.write_text(json.dumps({"last_pulled_cloud_id": 10}), encoding="utf-8")

            mem = MemoryManager.__new__(MemoryManager)
            mem.memory_dir = tmp
            mem.memory_file = str(Path(tmp) / "user_memory.json")
            mem.lock = threading.Lock()
            mem.facts = []
            extracted_calls = []
            mem.extract_facts_async = lambda client, mid, u, a: extracted_calls.append((u, a))

            llm = LLMProvider.__new__(LLMProvider)
            llm.max_history = 20
            llm.history = []
            llm.compact_history = []
            llm.max_compact_history = 14
            llm._history_lock = threading.RLock()
            llm.memory = mem
            llm.routerai_client = object()
            llm.giga_client = None
            llm.giga_model_name = "GigaChat"
            llm.get_key_status = lambda: (False, True)
            llm._init_routerai = lambda: (True, "")

            class _Parser:
                pass

            parser = _Parser()
            parser.llm = llm

            sent = []

            class _FakeWS:
                closed = False

                async def send(self, raw_msg: str):
                    sent.append(json.loads(raw_msg))

            loop = asyncio.new_event_loop()
            bot = tg_mod.TelegramBotThread.__new__(tg_mod.TelegramBotThread)
            bot.ws = _FakeWS()
            bot.loop = loop

            orig_client = tg_mod.active_ws_client
            orig_queue = tg_mod.outgoing_queue
            tg_mod.active_ws_client = bot
            tg_mod.outgoing_queue = asyncio.Queue()
            tg_mod._initial_pull_completed = False
            tg_mod._last_snapshot_push_ts = 0.0

            async def _drain():
                while not tg_mod.outgoing_queue.empty():
                    sent.append(json.loads(tg_mod.outgoing_queue.get_nowait()))

            try:
                with patch.object(tg_mod, "SYNC_STATE_PATH", sync_file), \
                        patch.object(tg_mod, "get_command_parser", return_value=parser), \
                        patch.object(tg_mod, "_get_existing_parser", return_value=parser):
                    loop.run_until_complete(bot._handle_server_message({
                        "action": "cloud_history_pulled",
                        "messages": [
                            {"id": 9, "role": "user", "content": "Старый дубль", "created_at": 100.0},
                            {"id": 10, "role": "assistant", "content": "Старый ответ", "created_at": 101.0},
                            {"id": 12, "role": "assistant", "content": "Учту, что любишь кофе!", "created_at": 202.0},
                            {"id": 11, "role": "user", "content": "Запомни, я люблю кофе", "created_at": 200.0},
                        ],
                    }))
                    loop.run_until_complete(_drain())

                self.assertEqual([m["content"] for m in llm.compact_history], [
                    "[Telegram] Запомни, я люблю кофе",
                    "Учту, что любишь кофе!",
                ])
                self.assertEqual(extracted_calls, [("Запомни, я люблю кофе", "Учту, что любишь кофе!")])
                saved = json.loads(sync_file.read_text(encoding="utf-8"))
                self.assertEqual(saved["last_pulled_cloud_id"], 12)
                self.assertEqual([m["action"] for m in sent], ["ack_cloud_history", "push_context_snapshot"])
                self.assertEqual(sent[0]["max_id"], 12)
                self.assertEqual(sent[1]["messages"][0]["content"], "Запомни, я люблю кофе")
            finally:
                tg_mod.active_ws_client = orig_client
                tg_mod.outgoing_queue = orig_queue
                loop.close()

    def test_05_throttling_and_force_direct_ws_flush(self):
        from services.telegram import telegram_bot as tg_mod

        sent_direct = []

        class _FakeWS:
            closed = False

            async def send(self, raw_msg: str):
                sent_direct.append(json.loads(raw_msg))

        loop = asyncio.new_event_loop()
        bot = tg_mod.TelegramBotThread.__new__(tg_mod.TelegramBotThread)
        bot.ws = _FakeWS()
        bot.loop = loop

        orig_client = tg_mod.active_ws_client
        orig_queue = tg_mod.outgoing_queue
        tg_mod.active_ws_client = bot
        tg_mod.outgoing_queue = asyncio.Queue()
        tg_mod._initial_pull_completed = True
        tg_mod._last_snapshot_push_ts = time.time()

        try:
            with patch.object(tg_mod, "_get_existing_parser", return_value=None):
                self.assertFalse(tg_mod.push_context_snapshot_to_server(force=False))

                async def _run_inside_loop():
                    ok = tg_mod.push_context_snapshot_to_server(force=True)
                    self.assertTrue(ok)
                    await asyncio.sleep(0.05)

                loop.run_until_complete(_run_inside_loop())
                self.assertEqual(len(sent_direct), 1)
                self.assertEqual(sent_direct[0]["action"], "push_context_snapshot")
        finally:
            tg_mod.active_ws_client = orig_client
            tg_mod.outgoing_queue = orig_queue
            loop.close()

    def test_06_remote_portrait_ops_applied_before_snapshot_and_acked(self):
        import threading
        from core.nlp.generative.llm_provider import LLMProvider
        from core.nlp.generative.memory import MemoryManager
        from services.telegram import telegram_bot as tg_mod

        with tempfile.TemporaryDirectory(prefix="akira_portrait_ops_sync_") as tmp:
            sync_file = Path(tmp) / "telegram_sync_state.json"
            sync_file.write_text(json.dumps({"last_pulled_cloud_id": 10}), encoding="utf-8")
            back_sync_calls = []

            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("core.nlp.generative.memory._notify_telegram_memory_sync", side_effect=lambda: back_sync_calls.append("sync")):
                mem = MemoryManager()
                mem.add_fact("Работает на Ubuntu", category="tech_and_projects", push_sync=False)
                mem.add_fact("Пьёт американо", category="preferences_and_style", push_sync=False)
                extracted_calls = []
                mem.extract_facts_async = lambda client, mid, u, a: extracted_calls.append((u, a))

                llm = LLMProvider.__new__(LLMProvider)
                llm.max_history = 20
                llm.history = []
                llm.compact_history = []
                llm.max_compact_history = 14
                llm._history_lock = threading.RLock()
                llm.memory = mem
                llm.routerai_client = object()
                llm.giga_client = None
                llm.giga_model_name = "GigaChat"
                llm.get_key_status = lambda: (False, True)
                llm._init_routerai = lambda: (True, "")

                class _Parser:
                    pass

                parser = _Parser()
                parser.llm = llm

                sent = []

                class _FakeWS:
                    closed = False

                    async def send(self, raw_msg: str):
                        sent.append(json.loads(raw_msg))

                loop = asyncio.new_event_loop()
                bot = tg_mod.TelegramBotThread.__new__(tg_mod.TelegramBotThread)
                bot.ws = _FakeWS()
                bot.loop = loop

                orig_client = tg_mod.active_ws_client
                orig_queue = tg_mod.outgoing_queue
                tg_mod.active_ws_client = bot
                tg_mod.outgoing_queue = asyncio.Queue()
                tg_mod._initial_pull_completed = False
                tg_mod._last_snapshot_push_ts = 0.0

                async def _drain():
                    while not tg_mod.outgoing_queue.empty():
                        sent.append(json.loads(tg_mod.outgoing_queue.get_nowait()))

                try:
                    with patch.object(tg_mod, "SYNC_STATE_PATH", sync_file), \
                            patch.object(tg_mod, "get_command_parser", return_value=parser), \
                            patch.object(tg_mod, "_get_existing_parser", return_value=parser):
                        loop.run_until_complete(bot._handle_server_message({
                            "action": "cloud_history_pulled",
                            "messages": [
                                {"id": 15, "role": "user", "content": "Я перешёл на Mint и перестал пить американо", "created_at": 300.0},
                                {"id": 16, "role": "assistant", "content": "Запомнила!", "created_at": 301.0},
                            ],
                            "portrait_ops": [
                                {"id": 1, "op": "update", "category": "tech_and_projects", "text": "Работает на Linux Mint", "old_text": "Работает на Ubuntu"},
                                {"id": 2, "op": "remove", "category": "preferences_and_style", "text": "", "old_text": "Пьёт американо"},
                                {"id": 3, "op": "add", "category": "preferences_and_style", "text": "Пьёт матчу", "old_text": ""},
                            ],
                        }))
                        loop.run_until_complete(_drain())

                        self.assertEqual(back_sync_calls, [])
                        self.assertEqual(extracted_calls, [])
                        self.assertEqual([m["action"] for m in sent], ["ack_cloud_history", "push_context_snapshot"])
                        self.assertEqual(sent[0]["max_id"], 16)
                        self.assertEqual(sent[0]["max_portrait_op_id"], 3)

                        pushed_summary = sent[1]["memory_summary"]
                        self.assertIn("Работает на Linux Mint", pushed_summary)
                        self.assertIn("Пьёт матчу", pushed_summary)
                        self.assertNotIn("Ubuntu", pushed_summary)
                        self.assertNotIn("американо", pushed_summary)

                        sent.clear()
                        loop.run_until_complete(bot._handle_server_message({
                            "action": "cloud_history_pulled",
                            "messages": [],
                            "portrait_ops": [
                                {"id": 3, "op": "add", "category": "preferences_and_style", "text": "Дубль старой ops", "old_text": ""},
                                {"id": 4, "op": "add", "category": "identity", "text": "Зовут Свят", "old_text": ""},
                            ],
                        }))
                        loop.run_until_complete(_drain())

                        self.assertEqual([m["action"] for m in sent], ["ack_cloud_history", "push_context_snapshot"])
                        self.assertEqual(sent[0]["max_id"], 16)
                        self.assertEqual(sent[0]["max_portrait_op_id"], 4)
                        self.assertIn("Зовут Свят", sent[1]["memory_summary"])
                        self.assertNotIn("Дубль старой ops", sent[1]["memory_summary"])

                        saved_state = json.loads(sync_file.read_text(encoding="utf-8"))
                        self.assertEqual(saved_state["last_pulled_cloud_id"], 16)
                        self.assertEqual(saved_state["last_pulled_portrait_op_id"], 4)
                finally:
                    tg_mod.active_ws_client = orig_client
                    tg_mod.outgoing_queue = orig_queue
                    loop.close()

    def test_07_fallback_extract_facts_async_when_portrait_ops_empty(self):
        import threading
        from core.nlp.generative.llm_provider import LLMProvider
        from core.nlp.generative.memory import MemoryManager
        from services.telegram import telegram_bot as tg_mod

        with tempfile.TemporaryDirectory(prefix="akira_portrait_fallback_") as tmp:
            sync_file = Path(tmp) / "telegram_sync_state.json"
            sync_file.write_text(json.dumps({"last_pulled_cloud_id": 20, "last_pulled_portrait_op_id": 5}), encoding="utf-8")

            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))):
                mem = MemoryManager()
                extracted_calls = []
                mem.extract_facts_async = lambda client, mid, u, a: extracted_calls.append((u, a))

                llm = LLMProvider.__new__(LLMProvider)
                llm.max_history = 20
                llm.history = []
                llm.compact_history = []
                llm.max_compact_history = 14
                llm._history_lock = threading.RLock()
                llm.memory = mem
                llm.routerai_client = object()
                llm.giga_client = None
                llm.giga_model_name = "GigaChat"
                llm.get_key_status = lambda: (False, True)
                llm._init_routerai = lambda: (True, "")

                class _Parser:
                    pass

                parser = _Parser()
                parser.llm = llm

                sent = []

                class _FakeWS:
                    closed = False

                    async def send(self, raw_msg: str):
                        sent.append(json.loads(raw_msg))

                loop = asyncio.new_event_loop()
                bot = tg_mod.TelegramBotThread.__new__(tg_mod.TelegramBotThread)
                bot.ws = _FakeWS()
                bot.loop = loop

                orig_client = tg_mod.active_ws_client
                orig_queue = tg_mod.outgoing_queue
                tg_mod.active_ws_client = bot
                tg_mod.outgoing_queue = asyncio.Queue()
                tg_mod._initial_pull_completed = False
                tg_mod._last_snapshot_push_ts = 0.0

                async def _drain():
                    while not tg_mod.outgoing_queue.empty():
                        sent.append(json.loads(tg_mod.outgoing_queue.get_nowait()))

                try:
                    with patch.object(tg_mod, "SYNC_STATE_PATH", sync_file), \
                            patch.object(tg_mod, "get_command_parser", return_value=parser), \
                            patch.object(tg_mod, "_get_existing_parser", return_value=parser):
                        loop.run_until_complete(bot._handle_server_message({
                            "action": "cloud_history_pulled",
                            "messages": [
                                {"id": 21, "role": "user", "content": "Я купил новую видеокарту RTX 5080", "created_at": 400.0},
                                {"id": 22, "role": "assistant", "content": "Крутой апгрейд!", "created_at": 401.0},
                            ],
                            "portrait_ops": [],
                        }))
                        loop.run_until_complete(_drain())

                        self.assertEqual(extracted_calls, [("Я купил новую видеокарту RTX 5080", "Крутой апгрейд!")])
                        self.assertEqual([m["action"] for m in sent], ["ack_cloud_history", "push_context_snapshot"])
                        self.assertEqual(sent[0]["max_id"], 22)
                        self.assertEqual(sent[0]["max_portrait_op_id"], 5)
                finally:
                    tg_mod.active_ws_client = orig_client
                    tg_mod.outgoing_queue = orig_queue
                    loop.close()


if __name__ == "__main__":
    unittest.main()
