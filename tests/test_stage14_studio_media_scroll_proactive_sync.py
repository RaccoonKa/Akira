import asyncio
import io
import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
import tempfile
import textwrap
import threading
import tokenize
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestStage14StudioMediaScrollProactiveSync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_01_no_hash_comments_in_new_and_edited_blocks(self):
        test_src = Path(__file__).read_text(encoding="utf-8")
        self.assertEqual(
            [t for t in tokenize.generate_tokens(io.StringIO(test_src).readline) if t.type == tokenize.COMMENT],
            [],
        )
        todo_marker = "TO" + "DO"
        self.assertNotIn(todo_marker, test_src)

        mem_src = (ROOT_DIR / "core" / "nlp" / "generative" / "memory.py").read_text(encoding="utf-8")
        self.assertEqual(
            [t for t in tokenize.generate_tokens(io.StringIO(mem_src).readline) if t.type == tokenize.COMMENT],
            [],
        )
        self.assertNotIn(todo_marker, mem_src)

        bot_src = (ROOT_DIR / "services" / "telegram" / "telegram_bot.py").read_text(encoding="utf-8")
        s_bot = bot_src.index("def _parse_cloud_timestamp")
        e_bot = bot_src.index("def _get_existing_parser")
        self.assertEqual(
            [t for t in tokenize.generate_tokens(io.StringIO(bot_src[s_bot:e_bot]).readline) if t.type == tokenize.COMMENT],
            [],
        )

        mp_src = (ROOT_DIR / "core" / "nlp" / "generative" / "media_provider.py").read_text(encoding="utf-8")
        s_mp = mp_src.index("_IMAGE_DIRECT_VERBS_RE")
        self.assertEqual(
            [t for t in tokenize.generate_tokens(io.StringIO(mp_src[s_mp:]).readline) if t.type == tokenize.COMMENT],
            [],
        )

        sf_src = (ROOT_DIR / "gui" / "windows" / "studio_frame.py").read_text(encoding="utf-8")
        s_sf = sf_src.index("class SmoothScrollArea")
        e_sf = sf_src.index("class MessageRail")
        self.assertEqual(
            [t for t in tokenize.generate_tokens(io.StringIO(sf_src[s_sf:e_sf]).readline) if t.type == tokenize.COMMENT],
            [],
        )

        cw_src = (ROOT_DIR / "gui" / "windows" / "chat_window.py").read_text(encoding="utf-8")
        s_cw = cw_src.index("    def _build_rounded_window_region")
        e_cw = cw_src.index("    def _prepare_linux_expand_window")
        self.assertEqual(
            [t for t in tokenize.generate_tokens(io.StringIO(textwrap.dedent(cw_src[s_cw:e_cw])).readline) if t.type == tokenize.COMMENT],
            [],
        )

    def test_02_proactive_assistant_pull_ui_and_open_loops_snapshot(self):
        from core.nlp.generative.llm_provider import LLMProvider
        from core.nlp.generative.memory import MemoryManager
        from services.telegram import telegram_bot as tg_mod

        with tempfile.TemporaryDirectory(prefix="akira_proactive_") as tmp:
            sync_file = Path(tmp) / "telegram_sync_state.json"
            sync_file.write_text(json.dumps({"last_pulled_cloud_id": 20}), encoding="utf-8")

            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("core.nlp.generative.memory._notify_telegram_memory_sync"):
                mem = MemoryManager()
                mem.add_fact("Светозар разрабатывает десктопного ассистента Акиру", category="tech_and_projects", push_sync=False)
                mem.add_open_loop("Задеплоить обновление akira_hub на VPS", context="Нужно проверить Docker-контейнер", push_sync=False)
                mem.add_open_loop("Подготовить презентацию", push_sync=False)
                closed_loop = mem.add_open_loop("Починить старый баг", push_sync=False)
                mem.close_open_loop(closed_loop["id"], push_sync=False)

            llm = LLMProvider.__new__(LLMProvider)
            llm.max_history = 20
            llm.history = []
            llm.compact_history = []
            llm.max_compact_history = 14
            llm._history_lock = threading.RLock()
            llm.memory = mem
            llm.routerai_client = None
            llm.giga_client = None
            llm.giga_model_name = "GigaChat"
            llm.get_key_status = lambda: (False, False)

            class _Parser:
                pass

            parser = _Parser()
            parser.llm = llm

            ui_feed_entries = []

            class _FakeChatHistory:
                def append(self, text: str):
                    ui_feed_entries.append(text)

            class _FakeMainWindow:
                chat_history = _FakeChatHistory()

            sent = []

            class _FakeWS:
                closed = False

                async def send(self, raw_msg: str):
                    sent.append(json.loads(raw_msg))

            loop = asyncio.new_event_loop()
            bot = tg_mod.TelegramBotThread.__new__(tg_mod.TelegramBotThread)
            bot.ws = _FakeWS()
            bot.loop = loop

            orig_mw = tg_mod.main_window_instance
            orig_client = tg_mod.active_ws_client
            orig_queue = tg_mod.outgoing_queue
            tg_mod.main_window_instance = _FakeMainWindow()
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
                            {"id": 22, "role": "assistant", "content": "Как продвигается деплой akira_hub на VPS?", "created_at": "2026-12-05T09:10:00"},
                            {"id": 21, "role": "assistant", "content": "Доброе утро, Светозар!", "created_at": 1700000100.0},
                        ],
                    }))
                    loop.run_until_complete(_drain())

                    self.assertEqual([m["role"] for m in llm.compact_history], ["assistant", "assistant"])
                    self.assertEqual([m["content"] for m in llm.compact_history], [
                        "Доброе утро, Светозар!",
                        "Как продвигается деплой akira_hub на VPS?",
                    ])
                    self.assertEqual(ui_feed_entries, [
                        "Акира: Доброе утро, Светозар!",
                        "Акира: Как продвигается деплой akira_hub на VPS?",
                    ])
                    self.assertEqual([m["action"] for m in sent], ["ack_cloud_history", "push_context_snapshot"])
                    self.assertEqual(sent[0]["max_id"], 22)
                    snapshot_summary = sent[1]["memory_summary"]
                    self.assertLessEqual(len(snapshot_summary), 2000)
                    self.assertIn("Незакрытые дела:", snapshot_summary)
                    self.assertIn("Задеплоить обновление akira_hub на VPS", snapshot_summary)
                    self.assertIn("Подготовить презентацию", snapshot_summary)
                    self.assertNotIn("Починить старый баг", snapshot_summary)

                    sent.clear()
                    loop.run_until_complete(bot._handle_server_message({
                        "action": "cloud_history_pulled",
                        "messages": [
                            {"id": 21, "role": "assistant", "content": "Доброе утро, Светозар!", "created_at": 1700000100.0},
                            {"id": 22, "role": "assistant", "content": "Как продвигается деплой akira_hub на VPS?", "created_at": "2026-12-05T09:10:00"},
                        ],
                    }))
                    loop.run_until_complete(_drain())
                    self.assertEqual(len(llm.compact_history), 2)
                    self.assertEqual(len(ui_feed_entries), 2)
            finally:
                tg_mod.main_window_instance = orig_mw
                tg_mod.active_ws_client = orig_client
                tg_mod.outgoing_queue = orig_queue
                loop.close()

    def test_03_studio_smooth_scroll_and_smart_autoscroll(self):
        from PyQt6.QtCore import QPoint, QPointF, Qt
        from PyQt6.QtGui import QWheelEvent
        from PyQt6.QtWidgets import QLabel, QVBoxLayout, QWidget
        from gui.windows.studio_frame import SmoothScrollArea, StudioFloatingDock

        app = self.app
        scroll = SmoothScrollArea()
        scroll.resize(360, 260)
        container = QWidget()
        layout = QVBoxLayout(container)
        for idx in range(40):
            lbl = QLabel(f"Строка текста #{idx} для тестирования плавной прокрутки и умного автоскролла.")
            lbl.setFixedHeight(28)
            layout.addWidget(lbl)
        scroll.setWidget(container)
        scroll.show()
        app.processEvents()

        v_bar = scroll.verticalScrollBar()
        self.assertGreater(v_bar.maximum(), 200)
        scroll.smooth_scroll_to_bottom(force=True)
        for _ in range(40):
            scroll._on_smooth_step()
        app.processEvents()
        bottom_pos = v_bar.value()
        self.assertGreater(bottom_pos, v_bar.maximum() - 5)
        self.assertFalse(scroll.user_scrolled_up)

        wheel_up = QWheelEvent(
            QPointF(100, 100),
            QPointF(100, 100),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        scroll.wheelEvent(wheel_up)
        self.assertTrue(scroll.user_scrolled_up)
        self.assertLessEqual(abs(scroll._velocity), 18.0)

        for _ in range(25):
            scroll._on_smooth_step()
        scrolled_pos = v_bar.value()
        self.assertLess(scrolled_pos, bottom_pos - 20)
        self.assertGreater(scrolled_pos, bottom_pos - 120)

        v_bar.setMaximum(v_bar.maximum() + 180)
        scroll.smooth_scroll_to_bottom()
        self.assertEqual(v_bar.value(), scrolled_pos)
        self.assertIsNone(scroll._auto_target)

        scroll.reset_auto_scroll()
        self.assertFalse(scroll.user_scrolled_up)
        self.assertIsNotNone(scroll._auto_target)
        scroll.close()

        dock = StudioFloatingDock(font_family="Sans Serif")
        self.assertFalse(hasattr(dock, "media_mode_btn"))
        self.assertFalse(hasattr(dock, "media_popup"))
        dock.close()

    def test_04_smart_media_intent_detection_and_manifest_update(self):
        from core.database import chat_db as cdb
        from core.nlp.generative.media_provider import detect_media_generation_intent
        from gui.windows import studio_frame as sf_mod

        self.assertEqual(detect_media_generation_intent("Нарисуй киберпанк кота под дождём"), "image")
        self.assertEqual(detect_media_generation_intent("Сгенерируй фото заката над океаном"), "image")
        self.assertEqual(detect_media_generation_intent("Сделай логотип для космического проекта"), "image")
        self.assertEqual(detect_media_generation_intent("Создай обои в стиле аниме"), "image")
        self.assertEqual(detect_media_generation_intent("Нарисуй обложку для синтвейв трека"), "image")

        self.assertEqual(detect_media_generation_intent("Сочини синтвейв трек в стиле 80-х"), "music")
        self.assertEqual(detect_media_generation_intent("Сгенерируй музыку lofi для ночного кодинга"), "music")
        self.assertEqual(detect_media_generation_intent("Напиши песню про звёздное небо"), "music")
        self.assertEqual(detect_media_generation_intent("Сделай бит в стиле фонк"), "music")
        self.assertEqual(detect_media_generation_intent("Сгенерируй аудио эмбиент"), "music")

        self.assertIsNone(detect_media_generation_intent("Включи музыку в Яндекс Музыке"))
        self.assertIsNone(detect_media_generation_intent("Поставь мой любимый трек"))
        self.assertIsNone(detect_media_generation_intent("Что изображено на этой картинке?"))
        self.assertIsNone(detect_media_generation_intent("Напиши код на python для генерации картинок"))
        self.assertIsNone(detect_media_generation_intent("Нарисуй mermaid схему архитектуры"))
        self.assertIsNone(detect_media_generation_intent("Напиши текст песни про осень"))
        self.assertIsNone(detect_media_generation_intent("Привет, как у тебя дела?"))

        manifest_path = ROOT_DIR / "assets" / "akira_manifesto.md"
        if not manifest_path.exists():
            manifest_path = ROOT_DIR / "assets" / "akira_manifesto.template.md"
        manifest_text = manifest_path.read_text(encoding="utf-8")
        self.assertNotIn("круглую кнопку режимов", manifest_text)
        self.assertNotIn("иконка искр", manifest_text)

        llm_text = (ROOT_DIR / "core" / "nlp" / "generative" / "llm_provider.py").read_text(encoding="utf-8")
        self.assertNotIn("круглая кнопка режимов генерации", llm_text)

        with tempfile.TemporaryDirectory(prefix="akira_studio_route_") as tmp, \
                patch.object(cdb, "get_db_path", return_value=os.path.join(tmp, "studio_route.db")):
            test_db = cdb.StudioChatDatabase()
            created_workers = []

            class _FakeMediaWorker:
                def __init__(self, media_type, prompt, attached_file=None, parent=None):
                    self.media_type = media_type
                    self.prompt = prompt
                    self.media_ready = MagicMock()
                    self.media_failed = MagicMock()
                    created_workers.append(("media", media_type, prompt))

                def start(self):
                    pass

            class _FakeTextWorker:
                def __init__(self, parser, text, attached_file=None, model=None, parent=None):
                    self.result_ready = MagicMock()
                    created_workers.append(("text", model, text))

                def start(self):
                    pass

            class _FakeMain:
                command_parser = MagicMock()

            with patch("gui.windows.studio_frame.studio_db", test_db), \
                    patch.object(sf_mod, "StudioMediaWorker", _FakeMediaWorker), \
                    patch.object(sf_mod, "StudioWorker", _FakeTextWorker):
                frame = sf_mod.StudioFrame(main_window=_FakeMain())
                try:
                    frame._on_user_submit("Нарисуй неон-лису", "", "kasumi")
                    frame._on_user_submit("Сочини синтвейв трек", "", "kasumi")
                    frame._on_user_submit("Объясни этот алгоритм", "", "kasumi")
                finally:
                    frame.anim_timer.stop()
                    frame.close()

            self.assertEqual(created_workers, [
                ("media", "image", "Нарисуй неон-лису"),
                ("media", "music", "Сочини синтвейв трек"),
                ("text", "kasumi", "Объясни этот алгоритм"),
            ])

    def test_05_windows_rounded_corner_mask_and_dwm_attributes(self):
        from PyQt6.QtCore import QPoint, Qt
        from core.database import chat_db as cdb
        from core.utils.config import DEFAULT_CONFIG
        from gui.windows import chat_window as cw_mod

        with tempfile.TemporaryDirectory(prefix="akira_win_corners_") as tmp, \
                patch.object(cdb, "get_db_path", return_value=os.path.join(tmp, "win_corners.db")):
            test_db = cdb.StudioChatDatabase()
            dwm_calls = []

            def _fake_dwm(hwnd, attr, ptr, size):
                dwm_calls.append(int(attr))
                return 0

            with patch.object(cw_mod, "STTThread", return_value=MagicMock()), \
                    patch.object(cw_mod, "TTSThread", return_value=MagicMock()), \
                    patch.object(cw_mod, "VisionThread"), \
                    patch.object(cw_mod, "UpdateCheckerThread"), \
                    patch.object(cw_mod, "CommandParser", return_value=MagicMock()), \
                    patch.object(cw_mod, "_DwmSetWindowAttribute", side_effect=_fake_dwm), \
                    patch.object(cw_mod.sys, "platform", "win32"), \
                    patch("gui.windows.studio_frame.studio_db", test_db), \
                    patch("core.utils.config.get_user_data_path", side_effect=lambda *p: os.path.join(tmp, *p)):
                mw = cw_mod.MainWindow(dict(DEFAULT_CONFIG))
                try:
                    self.assertTrue(mw.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
                    self.assertFalse(mw.autoFillBackground())
                    self.assertFalse(mw.studio_panel.autoFillBackground())
                    self.assertIn(cw_mod.DWMWA_WINDOW_CORNER_PREFERENCE, dwm_calls)

                    collapsed_mask = mw.mask()
                    self.assertFalse(collapsed_mask.isEmpty())
                    self.assertFalse(collapsed_mask.contains(QPoint(mw.EXTENDED_WIDTH - mw.NORMAL_WIDTH, 0)))
                    self.assertFalse(collapsed_mask.contains(QPoint(mw.EXTENDED_WIDTH - 1, 0)))
                    self.assertFalse(collapsed_mask.contains(QPoint(mw.EXTENDED_WIDTH - mw.NORMAL_WIDTH, mw.WINDOW_HEIGHT - 1)))
                    self.assertFalse(collapsed_mask.contains(QPoint(mw.EXTENDED_WIDTH - 1, mw.WINDOW_HEIGHT - 1)))
                    self.assertTrue(collapsed_mask.contains(QPoint(mw.EXTENDED_WIDTH - mw.NORMAL_WIDTH + 24, 24)))

                    for w_step in (450, 620, 760):
                        mw._on_expand_step(w_step)
                        step_mask = mw.mask()
                        x_left = mw.EXTENDED_WIDTH - w_step
                        self.assertFalse(step_mask.isEmpty())
                        self.assertFalse(step_mask.contains(QPoint(x_left, 0)))
                        self.assertFalse(step_mask.contains(QPoint(x_left, mw.WINDOW_HEIGHT - 1)))
                        self.assertTrue(step_mask.contains(QPoint(x_left + 24, 24)))
                finally:
                    mw.shutdown()
                    mw.close()

    def test_06_sensitive_portrait_memory_multi_ops_semantic_overwrite_and_recent_context(self):
        from core.nlp.generative.memory import MemoryManager

        with tempfile.TemporaryDirectory(prefix="akira_mem_sens_") as tmp:
            sync_calls = []
            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("core.nlp.generative.memory._notify_telegram_memory_sync", side_effect=lambda: sync_calls.append("sync")):
                mm = MemoryManager()
                mm.add_fact("Основная ОС — Windows 11", category="tech_and_projects", push_sync=False)
                mm.add_fact("Использует видеокарту RTX 3070", category="tech_and_projects", push_sync=False)

                captured_prompts = []
                responses = [
                    json.dumps({
                        "operations": [
                            {
                                "action": "UPDATE",
                                "category": "tech_and_projects",
                                "old_item": "видеокарта RTX 3070",
                                "new_item": "Использует видеокарту RTX 5080",
                            },
                            {
                                "action": "ADD",
                                "category": "tech_and_projects",
                                "new_item": "Основная ОС — Linux Mint Cinnamon",
                            },
                            {
                                "action": "ADD",
                                "category": "preferences_and_style",
                                "new_item": "Любит синтвейв по вечерам",
                            },
                        ],
                        "portrait_summary": "Светозар работает на Linux Mint Cinnamon с RTX 5080 и любит синтвейв.",
                    }, ensure_ascii=False),
                    json.dumps({
                        "action": "ADD",
                        "category": "preferences_and_style",
                        "new_item": "Пьёт матча латте каждый день",
                    }, ensure_ascii=False),
                ]

                class _FakeResp:
                    def __init__(self, text: str):
                        class _Msg:
                            content = text
                            reasoning = ""

                        class _Choice:
                            message = _Msg()

                        self.choices = [_Choice()]

                class _FakeCompletions:
                    @staticmethod
                    def create(model, messages, temperature=0.2, max_tokens=560):
                        captured_prompts.append(messages[0]["content"])
                        return _FakeResp(responses.pop(0))

                class _FakeChat:
                    completions = _FakeCompletions()

                class _FakeClient:
                    chat = _FakeChat()

                client = _FakeClient()
                recent_ctx = [
                    {"role": "user", "content": "Я обновил видеокарту"},
                    {"role": "assistant", "content": "Ого, какую модель взял?"},
                ]
                mm._extract_worker(
                    client,
                    "deepseek/deepseek-v4.1-flash",
                    "RTX 5080, ещё перешёл на Linux Mint и слушаю синтвейв",
                    "Мощный апгрейд!",
                    recent_context=recent_ctx,
                )
                self.assertIn("Недавний контекст до этого сообщения:", captured_prompts[0])
                self.assertIn("Ого, какую модель взял?", captured_prompts[0])
                self.assertNotIn("Использует видеокарту RTX 3070", mm.facts)
                self.assertIn("Использует видеокарту RTX 5080", mm.facts)
                self.assertNotIn("Основная ОС — Windows 11", mm.facts)
                self.assertIn("Основная ОС — Linux Mint Cinnamon", mm.facts)
                self.assertIn("Любит синтвейв по вечерам", mm.facts)

                mm._extract_worker(
                    client,
                    "deepseek/deepseek-v4.1-flash",
                    "Включи музыку, я теперь обожаю матчу",
                    "Включаю!",
                )
                self.assertIn("Пьёт матча латте каждый день", mm.facts)
                self.assertEqual(len(sync_calls), 2)

    def test_07_studio_history_drawer_slow_smooth_slide_and_opacity(self):
        from PyQt6.QtCore import QParallelAnimationGroup, Qt
        from PyQt6.QtWidgets import QGraphicsBlurEffect, QGraphicsOpacityEffect
        from core.database import chat_db as cdb
        from gui.controllers import focus_animator as fa_mod
        from gui.windows import studio_frame as sf_mod

        with tempfile.TemporaryDirectory(prefix="akira_drawer_anim_") as tmp, \
                patch.object(cdb, "get_db_path", return_value=os.path.join(tmp, "drawer.db")):
            test_db = cdb.StudioChatDatabase()

            class _FakeMain:
                command_parser = None

            with patch("gui.windows.studio_frame.studio_db", test_db), \
                    patch.object(fa_mod, "is_offscreen_platform", return_value=False):
                frame = sf_mod.StudioFrame(main_window=_FakeMain())
                try:
                    frame.resize(498, 556)
                    self.assertTrue(frame.drawer.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
                    self.assertIsNone(frame.drawer.graphicsEffect())
                    frame.open_drawer()
                    self.assertEqual(frame.drawer.x(), 8)
                    self.assertEqual(frame.drawer.width(), frame.DRAWER_TARGET_WIDTH)
                    self.assertIsInstance(frame.drawer_anim, QParallelAnimationGroup)
                    self.assertIsInstance(frame.drawer.graphicsEffect(), QGraphicsBlurEffect)
                    self.assertNotIsInstance(frame.drawer.graphicsEffect(), QGraphicsOpacityEffect)
                    self.assertEqual(
                        frame.drawer.graphicsEffect().blurHints(),
                        QGraphicsBlurEffect.BlurHint.PerformanceHint,
                    )

                    frame.drawer_anim.setCurrentTime(0)
                    self.app.processEvents()
                    t0_img = frame.drawer.grab().toImage()
                    self.assertEqual(t0_img.pixelColor(t0_img.width() // 2, t0_img.height() // 2).alpha(), 0)

                    frame.drawer_anim.setCurrentTime(160)
                    self.app.processEvents()
                    self.assertEqual(frame.drawer.x(), 8)
                    self.assertEqual(frame.drawer.width(), frame.DRAWER_TARGET_WIDTH)
                    mid_img = frame.drawer.grab().toImage()
                    self.assertLessEqual(mid_img.pixelColor(0, 0).alpha(), 15)
                    self.assertGreater(mid_img.pixelColor(mid_img.width() // 2, mid_img.height() // 2).alpha(), 20)
                    self.assertLess(mid_img.pixelColor(mid_img.width() // 2, mid_img.height() // 2).alpha(), 230)

                    frame.drawer_anim.stop()
                    frame.drawer_anim.finished.emit()
                    self.app.processEvents()
                    self.assertEqual(frame.drawer.x(), 8)
                    self.assertIsNone(frame.drawer.graphicsEffect())
                    self.assertFalse(frame.drawer._transition_active)

                    frame.close_drawer()
                    self.assertIsInstance(frame.drawer_anim, QParallelAnimationGroup)
                    self.assertIsInstance(frame.drawer.graphicsEffect(), QGraphicsBlurEffect)
                    frame.drawer_anim.stop()
                    frame.drawer_anim.finished.emit()
                    self.app.processEvents()
                    self.assertTrue(frame.drawer.isHidden())
                    self.assertIsNone(frame.drawer.graphicsEffect())
                finally:
                    frame._get_drawer_animator().stop_active()
                    frame.anim_timer.stop()
                    frame.close()

    def test_08_settings_portrait_summary_add_and_inline_fact_editing(self):
        from PyQt6.QtWidgets import QLineEdit, QMainWindow, QPushButton
        from core.nlp.generative.memory import MemoryManager
        from gui.windows.settings_window import SettingsFrame

        with tempfile.TemporaryDirectory(prefix="akira_settings_edit_") as tmp:
            sync_calls = []
            with patch("core.nlp.generative.memory.get_user_data_path", side_effect=lambda *p: str(Path(tmp).joinpath(*p))), \
                    patch("core.nlp.generative.memory._notify_telegram_memory_sync", side_effect=lambda: sync_calls.append("sync")):
                mm = MemoryManager()
                mm.add_fact("Пишет на Python", category="tech_and_projects", push_sync=False)

                host = QMainWindow()

                class _LLM:
                    memory = mm

                class _Parser:
                    llm = _LLM()

                host.command_parser = _Parser()
                panel = SettingsFrame(host)
                try:
                    panel.refresh_portrait_ui(reload_disk=True)

                    panel._on_edit_portrait_summary_clicked()
                    self.assertFalse(panel.portrait_summary_editor_box.isHidden())
                    panel.edit_portrait_summary.setPlainText("Светозар разрабатывает Акиру и любит матчу.")
                    panel._on_save_portrait_summary_clicked()
                    self.assertTrue(panel.portrait_summary_editor_box.isHidden())
                    self.assertEqual(panel.lbl_portrait_summary.text(), "Светозар разрабатывает Акиру и любит матчу.")
                    self.assertEqual(mm.get_portrait_snapshot()["portrait_summary"], "Светозар разрабатывает Акиру и любит матчу.")

                    panel.input_portrait_fact.setText("Обожает синтвейв")
                    idx_pref = panel.combo_portrait_category.findData("preferences_and_style")
                    self.assertNotEqual(idx_pref, -1)
                    panel.combo_portrait_category.setCurrentIndex(idx_pref)
                    panel._on_add_portrait_fact()
                    self.assertEqual(panel.input_portrait_fact.text(), "")
                    snap = mm.get_portrait_snapshot()
                    self.assertIn("Обожает синтвейв", snap["categories"]["preferences_and_style"])

                    edit_btns = panel.portrait_items_container.findChildren(QPushButton, "PortraitEditBtn")
                    self.assertEqual(len(edit_btns), 2)
                    edit_btns[0].click()
                    inline_inputs = [
                        inp for inp in panel.portrait_items_container.findChildren(QLineEdit)
                        if not inp.isHidden()
                    ]
                    self.assertEqual(len(inline_inputs), 1)
                    inline_inputs[0].setText("Пишет Акиру на Python и Qt6")
                    save_btns = [
                        btn for btn in panel.portrait_items_container.findChildren(QPushButton, "PortraitSaveBtn")
                        if not btn.isHidden()
                    ]
                    self.assertEqual(len(save_btns), 1)
                    save_btns[0].click()

                    updated_snap = mm.get_portrait_snapshot()
                    self.assertNotIn("Пишет на Python", updated_snap["categories"]["tech_and_projects"])
                    self.assertIn("Пишет Акиру на Python и Qt6", updated_snap["categories"]["tech_and_projects"])
                    self.assertEqual(len(sync_calls), 3)
                finally:
                    panel.deleteLater()
                    host.deleteLater()
                    self.app.processEvents()

    def test_09_drawer_first_open_action_buttons_and_precise_high_fps_timers(self):
        from PyQt6.QtCore import Qt
        import core.database.chat_db as cdb
        import gui.windows.studio_frame as sf_mod
        from gui.windows.chat_window import ChatFrame, BackgroundFrame, AkiraMicWidget
        from gui.windows.mini_window import AkiraMiniMicWidget
        from gui.windows.settings_window import SettingsFrame, SmoothScrollArea as SettingsScroll

        with tempfile.TemporaryDirectory(prefix="akira_drawer_btn_") as tmp, \
                patch.object(cdb, "get_db_path", return_value=os.path.join(tmp, "drawer.db")):
            test_db = cdb.StudioChatDatabase()
            s1 = test_db.create_session("История Обновлений Приложения Длинная Строка", "hikari")
            s2 = test_db.create_session("Совместная разработка проектов", "hikari")
            s3 = test_db.create_session("Чат", "kasumi")

            class _FakeMain:
                command_parser = None

            with patch("gui.windows.studio_frame.studio_db", test_db):
                frame = sf_mod.StudioFrame(main_window=_FakeMain())
                media = sf_mod.ImageMediaCard(state="loading", max_width=400)
                audio = sf_mod.AudioMediaCard(state="loading", max_width=400)
                mic = AkiraMicWidget()
                bg = BackgroundFrame()
                chat_panel = ChatFrame()
                settings_scroll = SettingsScroll()
                settings_panel = SettingsFrame()
                mini_mic = AkiraMiniMicWidget()
                try:
                    frame.resize(900, 680)
                    frame.show()
                    chat_panel.show()
                    settings_panel.show()
                    self.app.processEvents()

                    frame.open_drawer()
                    self.app.processEvents()

                    vp_w = frame.drawer.scroll.viewport().width()
                    self.assertGreater(vp_w, 200)
                    self.assertLessEqual(frame.drawer.list_container.width(), vp_w)

                    for sid in (s1, s2, s3):
                        card = frame.drawer.card_widgets[sid]
                        self.assertLessEqual(card.width(), vp_w)
                        eb = card.edit_btn.geometry()
                        db = card.del_btn.geometry()
                        self.assertTrue(card.edit_btn.isVisible())
                        self.assertTrue(card.del_btn.isVisible())
                        self.assertLess(eb.right(), db.left())
                        self.assertLessEqual(db.right(), card.width() - 1)

                    timers = [
                        frame.anim_timer,
                        frame.drawer.scroll._timer,
                        frame.thinking_status._shimmer_timer,
                        media._anim_timer,
                        audio._anim_timer,
                        mic.timer,
                        bg.timer,
                        chat_panel.timer,
                        chat_panel.thinking_label._shimmer_timer,
                        settings_panel.timer,
                        settings_scroll._timer,
                        mini_mic.timer,
                    ]
                    for t in timers:
                        self.assertEqual(t.timerType(), Qt.TimerType.PreciseTimer)
                        self.assertLessEqual(t.interval(), 9)
                finally:
                    media._anim_timer.stop()
                    audio._anim_timer.stop()
                    frame.anim_timer.stop()
                    mic.timer.stop()
                    bg.timer.stop()
                    chat_panel.timer.stop()
                    settings_panel.timer.stop()
                    mini_mic.timer.stop()
                    frame.close()
                    media.close()
                    audio.close()
                    mic.close()
                    bg.close()
                    chat_panel.close()
                    settings_panel.close()
                    settings_scroll.close()
                    mini_mic.close()
                    self.app.processEvents()

    def test_10_cooperative_worker_cancellation_and_safe_shutdown_without_terminate(self):
        import ast
        from PyQt6.QtCore import QThread
        from core.vision.vision_provider import VisionThread
        from core.utils.updater import DownloaderThread
        from gui.windows.chat_window import CommandWorker, MainWindow
        from gui.windows.studio_frame import StudioWorker

        for rel in (
            "core/vision/vision_provider.py",
            "services/telegram/telegram_bot.py",
            "audio/stt.py",
            "audio/tts.py",
            "core/utils/updater.py",
            "gui/windows/chat_window.py",
            "gui/windows/studio_frame.py",
        ):
            tree = ast.parse((ROOT_DIR / rel).read_text(encoding="utf-8"), filename=rel)
            term_calls = [
                n.lineno for n in ast.walk(tree)
                if isinstance(n, ast.Attribute) and n.attr == "terminate"
            ]
            self.assertEqual(term_calls, [], f"Forbidden QThread.terminate in {rel}: {term_calls}")

        emitted = []

        class _SlowParser:
            def process_command(self, text, **_kw):
                self.called = text
                return {"chat": "ok"}

        cmd_worker = CommandWorker(_SlowParser(), "привет")
        cmd_worker.result_ready.connect(lambda res: emitted.append(res))
        cmd_worker.stop()
        cmd_worker.run()
        self.assertEqual(emitted, [])

        studio_worker = StudioWorker(_SlowParser(), "привет")
        studio_worker.result_ready.connect(lambda res: emitted.append(res))
        studio_worker.stop()
        studio_worker.run()
        self.assertEqual(emitted, [])

        vt = VisionThread()
        vt.stop()
        self.assertTrue(vt._stop_event.is_set())
        self.assertTrue(vt._should_stop())

        dl = DownloaderThread("https://example.invalid/a.bin")
        dl.stop()
        self.assertTrue(dl._stop_event.is_set())

        with patch.object(QThread, "terminate", side_effect=AssertionError("terminate must not be called")):
            stopped_flag = []

            class _FakeWorker(QThread):
                def __init__(self):
                    super().__init__()
                    self._evt = threading.Event()

                def stop(self):
                    stopped_flag.append("stop")
                    self._evt.set()
                    self.requestInterruption()

                def run(self):
                    self._evt.wait(2.0)

            fw = _FakeWorker()
            fw.start()
            MainWindow._stop_worker_cooperatively(fw, stop_method="stop", wait_ms=1000)
            self.assertEqual(stopped_flag, ["stop"])
            self.assertFalse(fw.isRunning())

    def test_11_studio_title_worker_and_media_provider_finops_guards(self):
        import base64
        from types import SimpleNamespace
        from core.nlp.generative.media_provider import IMAGE_MODEL, MediaProvider
        from gui.windows.studio_frame import StudioTitleWorker
        from services.model_resolver import get_model_resolver
        from services.usage_tracker import UsageTracker

        with tempfile.TemporaryDirectory(prefix="akira_s14_finops_") as tmp:
            UsageTracker.clear_instances()
            tracker = UsageTracker(db_path=os.path.join(tmp, "usage_s14.db"))
            cfg_allow = {"daily_budget_limit_rub": 50.0, "ide_session_limit_rub": 25.0}

            seen_title_models = []

            class _TitleCompletions:
                def create(self, **kwargs):
                    seen_title_models.append(kwargs.get("model"))
                    return SimpleNamespace(
                        choices=[SimpleNamespace(message=SimpleNamespace(content="Настройка логов бюджета"))],
                        usage={"prompt_tokens": 80, "completion_tokens": 10, "cost": 0.02},
                    )

            fake_llm = SimpleNamespace(
                _routerai_api_key="sk-test",
                routerai_client=SimpleNamespace(chat=SimpleNamespace(completions=_TitleCompletions())),
                _init_routerai=lambda: (True, ""),
                _init_gigachat=lambda: (False, "no giga"),
            )
            fake_parser = SimpleNamespace(llm=fake_llm)

            worker_ok = StudioTitleWorker(fake_parser, 1, "настроить логирование и бюджет токенов", "Готово!")
            emitted_ok = []
            worker_ok.title_ready.connect(lambda sid, t: emitted_ok.append((sid, t)))
            with patch("services.usage_tracker.get_usage_tracker", return_value=tracker), \
                    patch("services.usage_tracker.load_config", return_value=cfg_allow):
                worker_ok.run()

            expected_background = get_model_resolver().get_model("background")
            self.assertEqual(seen_title_models, [expected_background])
            self.assertEqual(emitted_ok, [(1, "Настройка логов бюджета")])
            self.assertAlmostEqual(tracker.get_stats()["today"]["cost_rub"], 0.02, places=5)

            seen_title_models.clear()
            tracker.record_usage(source="studio", slot="uchuu", model_slug="google/gemini-4-neon", cost_rub=55.0)
            worker_blocked = StudioTitleWorker(fake_parser, 2, "настроить логирование и бюджет токенов", "Готово!")
            emitted_blocked = []
            worker_blocked.title_ready.connect(lambda sid, t: emitted_blocked.append((sid, t)))
            with patch("services.usage_tracker.get_usage_tracker", return_value=tracker), \
                    patch("services.usage_tracker.load_config", return_value=cfg_allow):
                worker_blocked.run()

            self.assertEqual(seen_title_models, [])
            self.assertEqual(len(emitted_blocked), 1)
            self.assertTrue(emitted_blocked[0][1])

            UsageTracker.clear_instances()
            media_tracker = UsageTracker(db_path=os.path.join(tmp, "usage_media.db"))
            mp = MediaProvider()
            tiny_png = base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
            )
            post_urls = []

            def _post_text_refusal_200(url, headers=None, json=None, timeout=None):
                post_urls.append(url)
                resp = MagicMock(status_code=200)
                resp.json.return_value = {
                    "choices": [{"message": {"content": "Не могу сгенерировать это изображение"}}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 12, "cost": 0.11},
                }
                return resp

            with patch.object(mp, "_get_api_key", return_value="sk-test"), \
                    patch("core.nlp.generative.media_provider.get_user_data_path", side_effect=lambda *p: os.path.join(tmp, *p)), \
                    patch("core.nlp.generative.media_provider.get_usage_tracker", return_value=media_tracker), \
                    patch("services.usage_tracker.load_config", return_value=cfg_allow), \
                    patch("core.nlp.generative.media_provider.requests.post", side_effect=_post_text_refusal_200):
                with self.assertRaises(RuntimeError) as err_ctx:
                    mp.generate_image("тест отказа")
                self.assertIn("Не могу сгенерировать", str(err_ctx.exception))
            self.assertEqual(len(post_urls), 1)
            self.assertAlmostEqual(media_tracker.get_stats()["today"]["cost_rub"], 0.11, places=5)

            post_urls.clear()

            def _post_404_then_images_200(url, headers=None, json=None, timeout=None):
                post_urls.append(url)
                if url.endswith("/chat/completions"):
                    r404 = MagicMock(status_code=404, text="not found")
                    r404.json.return_value = {"error": {"message": "not found"}}
                    return r404
                r200 = MagicMock(status_code=200)
                r200.json.return_value = {
                    "data": [{"b64_json": base64.b64encode(tiny_png).decode("ascii")}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 50, "cost": 0.35},
                }
                return r200

            with patch.object(mp, "_get_api_key", return_value="sk-test"), \
                    patch("core.nlp.generative.media_provider.get_user_data_path", side_effect=lambda *p: os.path.join(tmp, *p)), \
                    patch("core.nlp.generative.media_provider.get_usage_tracker", return_value=media_tracker), \
                    patch("services.usage_tracker.load_config", return_value=cfg_allow), \
                    patch("core.nlp.generative.media_provider.requests.post", side_effect=_post_404_then_images_200):
                img_path = mp.generate_image("неон закат")
                self.assertTrue(os.path.exists(img_path))
            self.assertEqual(len(post_urls), 2)
            self.assertAlmostEqual(media_tracker.get_stats()["today"]["cost_rub"], 0.46, places=5)

            post_urls.clear()
            media_tracker.record_usage(source="studio", slot="uchuu", model_slug=IMAGE_MODEL, cost_rub=60.0)
            with patch.object(mp, "_get_api_key", return_value="sk-test"), \
                    patch("core.nlp.generative.media_provider.get_usage_tracker", return_value=media_tracker), \
                    patch("services.usage_tracker.load_config", return_value=cfg_allow), \
                    patch("core.nlp.generative.media_provider.requests.post", side_effect=_post_text_refusal_200):
                with self.assertRaises(RuntimeError) as err_img_budget:
                    mp.generate_image("заблокированный арт")
                self.assertIn("дневной лимит", str(err_img_budget.exception).lower())
                with self.assertRaises(RuntimeError) as err_mus_budget:
                    mp.generate_music("заблокированный трек")
                self.assertIn("дневной лимит", str(err_mus_budget.exception).lower())
            self.assertEqual(post_urls, [])
            UsageTracker.clear_instances()


if __name__ == "__main__":
    unittest.main()
