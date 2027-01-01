import ast
import asyncio
import json
import os
import sqlite3
import tempfile
import tokenize
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from services.agent_adapters.antigravity_adapter import AntigravityAdapter
from services.agent_adapters.base import POINTER_PROMPT, DispatchResult, load_dispatch_config
from services.agent_adapters.codex_adapter import CodexAdapter
from services.agent_adapters.platform_helpers import (
    automate_vscode_paste,
    build_vscode_launch_command,
    copy_text_to_clipboard,
    find_vscode_command,
    inspect_vscode_workspace_trust,
)
from services.project_brief_generator import (
    BRIEF_SYSTEM_PROMPT,
    ProjectBriefGenerator,
    build_brief_messages,
)
from services.project_dispatcher import (
    detect_project_dispatch_intent,
    dispatch_project_task,
    preview_project_dispatch,
)
from services.project_paths import (
    ProjectConflictError,
    ProjectPathError,
    ensure_clean_project_target,
    resolve_project_dir,
    sanitize_project_slug,
)

ROOT_DIR = Path(__file__).resolve().parent.parent

VALID_BRIEF_MD = (
    "## 1. Цель проекта и границы MVP\n"
    "Создать лёгкий CLI-инструмент мониторинга.\n\n"
    "- Сбор базовых метрик\n"
    "- Вывод JSON отчёта\n\n"
    "## 2. Рекомендуемая структура папок и файлов\n"
    "```text\nsrc/\ntests/\n```\n\n"
    "## 3. Готовое содержимое .gitignore\n"
    "```gitignore\n.venv/\n__pycache__/\n```\n\n"
    "## 4. Настройка окружения\n"
    "```bash\npython3 -m venv .venv\n```\n\n"
    "## 5. Правила кода и критерии готовности\n"
    "- Проверить запуск тестами.\n"
)


class _QuotaError(RuntimeError):
    def __init__(self, message: str, status_code: int = 402):
        super().__init__(message)
        self.status_code = status_code


class TestProjectDispatcher(unittest.TestCase):
    def test_01_brief_cascade_uchuu_ok_and_token_economy_no_rp(self):
        calls: list[tuple[str, list[dict[str, str]], int, float]] = []

        def fake_caller(slot, messages, max_tokens, temperature):
            calls.append((slot, messages, max_tokens, temperature))
            return VALID_BRIEF_MD, "google/gemini-4-neon"

        direct_msgs = build_brief_messages("CLI монитор логов", notes="Без сторонних БД", target_os="Linux")
        self.assertEqual(len(direct_msgs), 2)

        gen = ProjectBriefGenerator(max_tokens=1400, temperature=0.25, slot_caller=fake_caller)
        res = gen.generate("CLI монитор логов", notes="Без сторонних БД", target_os="Linux")

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "uchuu")
        self.assertEqual(calls[0][2], 1400)
        self.assertLessEqual(calls[0][3], 0.3)

        sent_msgs = calls[0][1]
        self.assertEqual(len(sent_msgs), 2)
        self.assertEqual(sent_msgs[0]["role"], "system")
        self.assertEqual(sent_msgs[0]["content"], BRIEF_SYSTEM_PROMPT)
        self.assertEqual(sent_msgs[1]["role"], "user")
        combined = (sent_msgs[0]["content"] + "\n" + sent_msgs[1]["content"]).lower()
        for forbidden in ("капюшон", "худи", "рыжим котиком", "манифест", "флирт", "звёздочка", "акира"):
            self.assertNotIn(forbidden, combined)

        self.assertEqual(res.slot_used, "uchuu")
        self.assertEqual(res.model_used, "uchuu:google/gemini-4-neon")
        self.assertEqual(res.fallback_reason, "")
        self.assertTrue(len(res.summary_lines) >= 2)

    def test_02_brief_cascade_refusal_and_balance_fallbacks_no_redundant_retries(self):
        seen_refusal: list[str] = []

        def caller_refusal(slot, messages, max_tokens, temperature):
            seen_refusal.append(slot)
            if slot == "uchuu":
                return "Я не могу помочь с этим запросом, так как это нарушает политику безопасности.", "google/gemini-4-neon"
            return VALID_BRIEF_MD, "cognitivecomputations/dolphin-mistral-24b-venice-edition"

        gen_ref = ProjectBriefGenerator(slot_caller=caller_refusal)
        res_ref = gen_ref.generate("Анализатор сетевых пакетов", target_os="Linux")
        self.assertEqual(seen_refusal, ["uchuu", "kaiho"])
        self.assertEqual(res_ref.slot_used, "kaiho")
        self.assertIn("uchuu_refusal", res_ref.fallback_reason)

        seen_402: list[str] = []

        def caller_402(slot, messages, max_tokens, temperature):
            seen_402.append(slot)
            if slot == "uchuu":
                raise _QuotaError("HTTP 402 insufficient_funds", status_code=402)
            return VALID_BRIEF_MD, "cognitivecomputations/dolphin-mistral-24b-venice-edition"

        gen_402 = ProjectBriefGenerator(slot_caller=caller_402)
        res_402 = gen_402.generate("Трекер задач", target_os="Windows")
        self.assertEqual(seen_402, ["uchuu", "kaiho"])
        self.assertEqual(res_402.slot_used, "kaiho")
        self.assertIn("uchuu_balance_or_quota", res_402.fallback_reason)

        seen_kasumi: list[str] = []

        def caller_to_kasumi(slot, messages, max_tokens, temperature):
            seen_kasumi.append(slot)
            if slot == "uchuu":
                raise _QuotaError("429 rate limit exceeded", status_code=429)
            if slot == "kaiho":
                raise LookupError("routerai_kaiho_unavailable")
            return VALID_BRIEF_MD, "deepseek/deepseek-v4.1-flash"

        gen_kasumi = ProjectBriefGenerator(slot_caller=caller_to_kasumi)
        res_kasumi = gen_kasumi.generate("Парсер RSS", target_os="Linux")
        self.assertEqual(seen_kasumi, ["uchuu", "kaiho", "kasumi"])
        self.assertEqual(res_kasumi.slot_used, "kasumi")
        self.assertIn("uchuu_balance_or_quota", res_kasumi.fallback_reason)
        self.assertIn("kaiho_unavailable", res_kasumi.fallback_reason)

    def test_03_path_safety_slug_sanitization_and_non_empty_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "akira-auto"
            root.mkdir(parents=True, exist_ok=True)

            self.assertEqual(sanitize_project_slug("Телеграм Бот: Трекер!"), "telegram-bot-treker")
            self.assertEqual(sanitize_project_slug("CON"), "proj-con")
            self.assertEqual(sanitize_project_slug("nul.txt"), "proj-nul-txt")
            self.assertEqual(sanitize_project_slug("COM1"), "proj-com1")
            self.assertEqual(sanitize_project_slug("bad<>:\"|?*name...   "), "bad-name")

            for bad_slug in ("..", "../outside", "a/b", "a\\b", "/etc/passwd", "C:\\Windows"):
                with self.assertRaises(ProjectPathError):
                    resolve_project_dir(root, bad_slug, strict_slug=True)

            ok_dir = resolve_project_dir(root, "my-safe-app", strict_slug=True)
            self.assertEqual(ok_dir.parent, root.resolve())

            ok_dir.mkdir(parents=True, exist_ok=True)
            (ok_dir / "existing.txt").write_text("keep", encoding="utf-8")

            with self.assertRaises(ProjectConflictError):
                ensure_clean_project_target(root, "my-safe-app", allow_overwrite=False, allow_suffix_on_conflict=False)

            suffixed = ensure_clean_project_target(
                root,
                "my-safe-app",
                allow_overwrite=False,
                allow_suffix_on_conflict=True,
            )
            self.assertEqual(suffixed.name, "my-safe-app-2")
            self.assertEqual(suffixed.parent, root.resolve())

    def test_04_dispatch_creates_strictly_only_task_md_and_respects_dry_run_and_cline(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            projects_root = tmp_path / "projects"
            cfg_path = tmp_path / "agents_dispatch_config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "projects_root": str(projects_root),
                        "default_agent": "antigravity",
                        "auto_submit": False,
                        "startup_wait_sec": 0.0,
                        "brief_max_tokens": 1400,
                    }
                ),
                encoding="utf-8",
            )

            clinerules = ROOT_DIR / ".clinerules"
            clinerules_before = clinerules.read_text(encoding="utf-8") if clinerules.is_file() else None

            launched_cmds: list[list[str]] = []
            copied_texts: list[str] = []

            def fake_popen(cmd, **kwargs):
                launched_cmds.append(list(cmd))
                return SimpleNamespace(pid=12345)

            adapter = AntigravityAdapter(
                os_platform="linux",
                env={"XDG_SESSION_TYPE": "x11"},
                which_fn=lambda name: "/usr/bin/code" if name == "code" else None,
                popen_fn=fake_popen,
                qt_clipboard_fn=lambda text: (copied_texts.append(text), True)[1],
                sleep_fn=lambda _s: None,
            )
            gen = ProjectBriefGenerator(
                slot_caller=lambda slot, msgs, mt, t: (VALID_BRIEF_MD, "google/gemini-4-neon")
            )

            dry = dispatch_project_task(
                idea="Трекер привычек",
                slug_override="habit-tracker",
                dry_run=True,
                config_path=cfg_path,
                brief_generator=gen,
                adapter_registry={"antigravity": adapter},
                os_platform="linux",
            )
            self.assertTrue(dry.dry_run)
            self.assertEqual(dry.status, "clipboard_ready")
            self.assertFalse((projects_root / "habit-tracker").exists())
            self.assertEqual(launched_cmds, [])
            serialized = json.dumps(dry.to_dict(), ensure_ascii=False)
            self.assertIn("habit-tracker", serialized)

            real = dispatch_project_task(
                idea="Трекер привычек",
                slug_override="habit-tracker",
                dry_run=False,
                config_path=cfg_path,
                brief_generator=gen,
                adapter_registry={"antigravity": adapter},
                os_platform="linux",
            )
            self.assertFalse(real.dry_run)
            self.assertEqual(real.status, "clipboard_ready")
            self.assertEqual(real.prompt, POINTER_PROMPT)
            proj_dir = Path(real.project_dir)
            self.assertTrue(proj_dir.is_dir())
            entries = sorted(p.name for p in proj_dir.iterdir())
            self.assertEqual(entries, ["TASK.md"])
            self.assertFalse((proj_dir / ".git").exists())
            self.assertFalse((proj_dir / ".venv").exists())
            self.assertEqual(copied_texts, [POINTER_PROMPT])
            self.assertEqual(len(launched_cmds), 1)
            self.assertEqual(launched_cmds[0][:2], ["/usr/bin/code", "--new-window"])

            conflict = dispatch_project_task(
                idea="Другой проект",
                slug_override="habit-tracker",
                dry_run=False,
                config_path=cfg_path,
                brief_generator=gen,
                adapter_registry={"antigravity": adapter},
                os_platform="linux",
            )
            self.assertEqual(conflict.status, "error")
            self.assertIn("уже существует", conflict.detail.lower())

            if clinerules_before is not None:
                self.assertEqual(clinerules.read_text(encoding="utf-8"), clinerules_before)

    def test_05_platform_helpers_linux_x11_wayland_and_win32_mocks(self):
        self.assertEqual(
            find_vscode_command(os_platform="linux", which_fn=lambda n: "/usr/bin/code" if n == "code" else None),
            "/usr/bin/code",
        )
        self.assertEqual(
            find_vscode_command(
                configured_cmd="code-insiders",
                os_platform="linux",
                which_fn=lambda n: "/usr/bin/code-insiders" if n == "code-insiders" else None,
                isfile_fn=lambda _p: False,
            ),
            "/usr/bin/code-insiders",
        )

        win_env = {"LOCALAPPDATA": "C:\\Users\\Test\\AppData\\Local"}
        win_expected = os.path.join(
            win_env["LOCALAPPDATA"], "Programs", "Microsoft VS Code", "bin", "code.cmd"
        )
        self.assertEqual(
            find_vscode_command(
                os_platform="win32",
                which_fn=lambda _n: None,
                env=win_env,
                isfile_fn=lambda p: p == win_expected,
            ),
            win_expected,
        )

        win_launch = build_vscode_launch_command(
            win_expected, "C:\\Projects\\demo", "C:\\Projects\\demo\\TASK.md", os_platform="win32"
        )
        self.assertEqual(win_launch[:3], ["cmd.exe", "/c", win_expected])

        wayland_runs: list[list[str]] = []
        ok_wl, backend_wl = copy_text_to_clipboard(
            "Привет, мир!",
            os_platform="linux",
            env={"XDG_SESSION_TYPE": "wayland"},
            which_fn=lambda n: "/usr/bin/wl-copy" if n == "wl-copy" else None,
            run_fn=lambda cmd, **kw: (wayland_runs.append(list(cmd)), SimpleNamespace(returncode=0))[1],
            qt_clipboard_fn=lambda _t: False,
        )
        self.assertTrue(ok_wl)
        self.assertEqual(backend_wl, "wl-copy")
        self.assertEqual(wayland_runs[0], ["/usr/bin/wl-copy"])

        win_clip_calls: list[tuple[list[str], bytes]] = []
        ok_win, backend_win = copy_text_to_clipboard(
            "Прочитай TASK.md — кириллица!",
            os_platform="win32",
            which_fn=lambda n: "powershell.exe" if n == "powershell.exe" else None,
            run_fn=lambda cmd, **kw: (win_clip_calls.append((list(cmd), kw.get("input", b""))), SimpleNamespace(returncode=0))[1],
            qt_clipboard_fn=lambda _t: False,
        )
        self.assertTrue(ok_win)
        self.assertEqual(backend_win, "powershell_set_clipboard")
        self.assertEqual(win_clip_calls[0][1].decode("utf-8"), "Прочитай TASK.md — кириллица!")

        xdotool_called = False

        def fail_if_called(*args, **kwargs):
            nonlocal xdotool_called
            xdotool_called = True
            return SimpleNamespace(returncode=0, stdout="")

        wl_status, _ = automate_vscode_paste(
            project_name="demo",
            focus_hotkey="ctrl+shift+a",
            auto_submit=True,
            os_platform="linux",
            env={"XDG_SESSION_TYPE": "wayland"},
            which_fn=lambda n: "/usr/bin/xdotool" if n == "xdotool" else None,
            run_fn=fail_if_called,
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(wl_status, "clipboard_ready")
        self.assertFalse(xdotool_called)

        def x11_trust_runner(cmd, **kwargs):
            if "search" in cmd:
                return SimpleNamespace(returncode=0, stdout="99901\n")
            if "getwindowname" in cmd:
                return SimpleNamespace(returncode=0, stdout="Do you trust the authors of the files in this folder?")
            return SimpleNamespace(returncode=0, stdout="")

        trust_status, _ = automate_vscode_paste(
            project_name="demo",
            focus_hotkey="ctrl+shift+a",
            auto_submit=True,
            auto_accept_trust=False,
            os_platform="linux",
            env={"XDG_SESSION_TYPE": "x11"},
            which_fn=lambda n: "/usr/bin/xdotool" if n == "xdotool" else None,
            run_fn=x11_trust_runner,
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(trust_status, "needs_trust")

        win_no_focus_status, _ = automate_vscode_paste(
            project_name="demo",
            focus_hotkey="ctrl+shift+a",
            auto_submit=True,
            os_platform="win32",
            which_fn=lambda n: "powershell.exe" if n == "powershell.exe" else None,
            run_fn=lambda cmd, **kw: SimpleNamespace(returncode=0, stdout="NOT_FOCUSED\n"),
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(win_no_focus_status, "clipboard_ready")

    def test_06_vscode_trust_readonly_inspection_and_codex_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            projects_root = home / "Projects" / "akira-auto"
            projects_root.mkdir(parents=True, exist_ok=True)
            user_dir = home / ".config" / "Code" / "User"
            gs_dir = user_dir / "globalStorage"
            gs_dir.mkdir(parents=True, exist_ok=True)
            settings_file = user_dir / "settings.json"
            original_settings = '{"editor.fontSize": 14}'
            settings_file.write_text(original_settings, encoding="utf-8")

            untrusted = inspect_vscode_workspace_trust(projects_root, os_platform="linux", home_dir=home)
            self.assertTrue(untrusted["trust_enabled"])
            self.assertFalse(untrusted["parent_folder_trusted"])
            self.assertTrue(untrusted["needs_manual_parent_trust"])
            self.assertEqual(settings_file.read_text(encoding="utf-8"), original_settings)

            vscdb = gs_dir / "state.vscdb"
            conn = sqlite3.connect(str(vscdb))
            conn.execute("CREATE TABLE ItemTable (key TEXT UNIQUE, value BLOB)")
            trust_payload = json.dumps(
                {"uriTrustInfo": [{"uri": f"file://{projects_root}", "trusted": True}]}
            )
            conn.execute("INSERT INTO ItemTable (key, value) VALUES (?, ?)", ("content.workspaceTrust", trust_payload))
            conn.commit()
            conn.close()

            trusted = inspect_vscode_workspace_trust(projects_root, os_platform="linux", home_dir=home)
            self.assertTrue(trusted["parent_folder_trusted"])
            self.assertFalse(trusted["needs_manual_parent_trust"])

            codex = CodexAdapter(
                os_platform="linux",
                which_fn=lambda _n: None,
                run_fn=lambda *a, **kw: SimpleNamespace(returncode=1, stdout=""),
            )
            avail, _ = codex.is_available({"vscode_cmd": ""})
            self.assertFalse(avail)
            res = codex.dispatch(
                project_dir=projects_root / "demo",
                task_file=projects_root / "demo" / "TASK.md",
                prompt=POINTER_PROMPT,
                config={"vscode_cmd": ""},
            )
            self.assertIsInstance(res, DispatchResult)
            self.assertEqual(res.agent, "codex")
            self.assertEqual(res.status, "unavailable")

    def test_07_intent_detection_and_preview_and_ui_card_headless(self):
        self.assertIsNone(detect_project_dispatch_intent("Как сделать телеграмм бота на питоне?"))
        self.assertIsNone(detect_project_dispatch_intent("Подумаем над идеей трекера привычек"))

        preview_intent = detect_project_dispatch_intent("Создай проект парсер цен для антигравити")
        self.assertIsNotNone(preview_intent)
        self.assertEqual(preview_intent["agent"], "antigravity")
        self.assertFalse(preview_intent["immediate"])

        immediate_intent = detect_project_dispatch_intent("Сразу создай и передай в антигравити проект: CLI бэкапер")
        self.assertIsNotNone(immediate_intent)
        self.assertEqual(immediate_intent["agent"], "antigravity")
        self.assertTrue(immediate_intent["immediate"])

        codex_intent = detect_project_dispatch_intent("Подготовь проект и TASK.md в codex: мини-сервис")
        self.assertIsNotNone(codex_intent)
        self.assertEqual(codex_intent["agent"], "codex")

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "dispatch.json"
            cfg = load_dispatch_config(config_path=cfg_path, create_if_missing=True)
            self.assertEqual(cfg["default_agent"], "antigravity")
            self.assertEqual(cfg["brief_max_tokens"], 1400)
            self.assertFalse(cfg["auto_submit"])
            self.assertFalse(cfg["auto_accept_trust_dialog"])

            prev = preview_project_dispatch("CLI бэкапер", config_path=cfg_path, os_platform="linux")
            self.assertIn("cli-bekaper", prev["slug"])
            self.assertEqual(prev["agent"], "antigravity")

            from PyQt6.QtWidgets import QApplication
            from gui.widgets.project_dispatch_card import ProjectDispatchCard

            app = QApplication.instance() or QApplication([])
            card = ProjectDispatchCard(
                idea="CLI бэкапер",
                agent="antigravity",
                preview_data=prev,
                auto_launch=False,
            )
            self.assertTrue(card.btn_launch.isEnabled())
            card.btn_cancel.click()
            app.processEvents()
            self.assertFalse(card.btn_launch.isEnabled())
            self.assertIn("Отменено", card.lbl_status.text())
            card.close()

    def test_08_zero_comments_todos_double_slashes_and_b006_in_new_modules(self):
        target_files = [
            ROOT_DIR / "services" / "project_paths.py",
            ROOT_DIR / "services" / "project_brief_generator.py",
            ROOT_DIR / "services" / "project_dispatcher.py",
            ROOT_DIR / "services" / "agent_adapters" / "__init__.py",
            ROOT_DIR / "services" / "agent_adapters" / "base.py",
            ROOT_DIR / "services" / "agent_adapters" / "platform_helpers.py",
            ROOT_DIR / "services" / "agent_adapters" / "antigravity_adapter.py",
            ROOT_DIR / "services" / "agent_adapters" / "codex_adapter.py",
            ROOT_DIR / "gui" / "widgets" / "project_dispatch_card.py",
            ROOT_DIR / "tests" / "test_project_dispatcher.py",
        ]
        for path in target_files:
            self.assertTrue(path.is_file(), f"Missing {path}")
            src = path.read_text(encoding="utf-8")
            with tokenize.open(str(path)) as fh:
                comments = [
                    (tok.start[0], tok.string)
                    for tok in tokenize.generate_tokens(fh.readline)
                    if tok.type == tokenize.COMMENT
                ]
            self.assertEqual(comments, [], f"Forbidden # comments in {path}: {comments}")

            for idx, line in enumerate(src.splitlines(), start=1):
                stripped = line.strip()
                self.assertFalse(stripped.startswith("#"), f"Line {idx} in {path} starts with #")
                self.assertNotIn("TO" + "DO", stripped, f"Forbidden placeholder found at {path}:{idx}")
                self.assertNotIn("FIX" + "ME", stripped, f"Forbidden marker found at {path}:{idx}")
                self.assertNotIn("\x2f*", stripped, f"Block comment marker at {path}:{idx}")
                if "\x2f\x2f" in stripped:
                    self.assertIn("://", stripped, f"Double slash outside URL at {path}:{idx}: {stripped}")

            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for default in list(node.args.defaults) + list(node.args.kw_defaults):
                        if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                            self.fail(f"Mutable default (B006) in {path}:{node.lineno}")

    def test_09_telegram_ws_dispatch_project_dry_run_empty_and_exception(self):
        from PyQt6.QtWidgets import QApplication
        from services.telegram import telegram_bot as tb_mod

        QApplication.instance() or QApplication([])
        bot = tb_mod.TelegramBotThread()
        sent: list[dict] = []
        captured_kwargs: list[dict] = []
        clipboard_emitted: list[str] = []
        bot.clipboard_copy_requested.connect(clipboard_emitted.append)

        def fake_enqueue(msg: dict):
            sent.append(msg)

        def fake_dispatch_ok(**kwargs):
            captured_kwargs.append(kwargs)
            return DispatchResult(
                agent=kwargs.get("agent") or "antigravity",
                status="clipboard_ready",
                os_platform="linux",
                project_dir="/tmp/akira-auto/demo-proj",
                task_file="/tmp/akira-auto/demo-proj/TASK.md",
                prompt=POINTER_PROMPT,
                model_used="uchuu:google/gemini-4-neon",
                fallback_reason="",
                detail="dry_run ok" if kwargs.get("dry_run") else "dispatched ok",
                dry_run=bool(kwargs.get("dry_run", False)),
                summary_lines=["Цель проекта"],
            )

        with patch.object(tb_mod, "_enqueue_message", side_effect=fake_enqueue):
            with patch("services.project_dispatcher.dispatch_project_task", side_effect=fake_dispatch_ok):
                asyncio.run(
                    bot._handle_server_message(
                        {
                            "action": "dispatch_project",
                            "req_id": "req-dry-1",
                            "payload": {
                                "idea": "Трекер привычек",
                                "notes": "На Python",
                                "agent": "antigravity",
                                "dry_run": True,
                                "allow_overwrite": True,
                            },
                        }
                    )
                )

            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0]["req_id"], "req-dry-1")
            dry_pl = sent[0]["payload"]
            self.assertTrue(dry_pl["ok"])
            self.assertTrue(dry_pl["dry_run"])
            self.assertEqual(dry_pl["status"], "clipboard_ready")
            self.assertEqual(dry_pl["model_used"], "uchuu:google/gemini-4-neon")
            self.assertFalse(captured_kwargs[0]["allow_overwrite"])
            self.assertTrue(captured_kwargs[0]["allow_suffix_on_conflict"])
            json.dumps(sent[0], ensure_ascii=False)
            self.assertEqual(clipboard_emitted, [])

            with patch("services.project_dispatcher.dispatch_project_task", side_effect=fake_dispatch_ok):
                asyncio.run(
                    bot._handle_server_message(
                        {
                            "action": "dispatch_project",
                            "req_id": "req-live-1",
                            "payload": {
                                "idea": "Трекер привычек",
                                "dry_run": False,
                            },
                        }
                    )
                )
            self.assertEqual(sent[-1]["req_id"], "req-live-1")
            self.assertTrue(sent[-1]["payload"]["ok"])
            self.assertEqual(clipboard_emitted, [POINTER_PROMPT])

            with patch("services.project_dispatcher.dispatch_project_task", side_effect=AssertionError("should not be called")):
                asyncio.run(
                    bot._handle_server_message(
                        {
                            "action": "dispatch_project",
                            "req_id": "req-empty-1",
                            "payload": {"idea": "   "},
                        }
                    )
                )
            self.assertEqual(sent[-1]["req_id"], "req-empty-1")
            self.assertFalse(sent[-1]["payload"]["ok"])
            self.assertEqual(sent[-1]["payload"]["error"], "Пустая идея проекта")

            with patch("services.project_dispatcher.dispatch_project_task", side_effect=RuntimeError("VS Code crashed")):
                asyncio.run(
                    bot._handle_server_message(
                        {
                            "action": "dispatch_project",
                            "req_id": "req-err-1",
                            "payload": {"idea": "Парсер логов"},
                        }
                    )
                )
            self.assertEqual(sent[-1]["req_id"], "req-err-1")
            err_pl = sent[-1]["payload"]
            self.assertFalse(err_pl["ok"])
            self.assertEqual(err_pl["status"], "error")
            self.assertIn("VS Code crashed", err_pl["error"])
            json.dumps(sent[-1], ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()
