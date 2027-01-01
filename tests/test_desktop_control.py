import ast
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest

from services.desktop_control.clipboard_tools import InMemoryClipboardHistory
from services.desktop_control.dispatcher import DesktopControlDispatcher
from services.desktop_control.file_manager import (
    apply_organize_plan,
    plan_organize_directory,
    read_text_file_tail,
    search_files,
    undo_last_organize,
)
from services.desktop_control.intent_parser import parse_desktop_intent
from services.desktop_control.models import ConfirmationPlan, RiskLevel
from services.desktop_control.safety import (
    is_blocked_system_path,
    is_protected_process,
    looks_like_secret,
    validate_organize_directory,
    validate_readable_file,
)
from services.desktop_control.system_inspector import (
    execute_kill_process,
    find_port_owner,
    get_disk_usage,
    get_docker_status,
    get_top_processes,
    prepare_kill_process,
)
from services.desktop_control.system_toggles import (
    get_brightness,
    media_control,
    set_brightness,
    set_mic_mute,
    start_caffeine,
    stop_caffeine,
    switch_audio_output,
)
from services.desktop_control.window_scenes import (
    MonitorRect,
    WindowInfo,
    apply_scene,
    list_windows,
    move_window_to_monitor,
    tile_two_windows,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = REPO_ROOT / "services" / "desktop_control"


class _FakeNoSuchProcess(Exception):
    pass


class _FakeAccessDenied(Exception):
    pass


class _FakeZombieProcess(Exception):
    pass


class _FakeTimeoutExpired(Exception):
    pass


class _FakeProcess:
    def __init__(self, pid: int, name: str, rss_mb: float, cpu: float, refuse_terminate: bool = False):
        self.pid = pid
        self._name = name
        self._rss = int(rss_mb * 1024 * 1024)
        self._cpu = cpu
        self.refuse_terminate = refuse_terminate
        self.terminated = False
        self.killed = False
        self.info = {
            "pid": pid,
            "name": name,
            "memory_info": SimpleNamespace(rss=self._rss),
            "cpu_percent": cpu,
        }

    def name(self):
        return self._name

    def memory_info(self):
        return SimpleNamespace(rss=self._rss)

    def cpu_percent(self, interval=None):
        return self._cpu

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        if self.refuse_terminate and not self.killed:
            raise _FakeTimeoutExpired("timed out")
        return 0


class _FakePsutil:
    NoSuchProcess = _FakeNoSuchProcess
    AccessDenied = _FakeAccessDenied
    ZombieProcess = _FakeZombieProcess
    TimeoutExpired = _FakeTimeoutExpired

    def __init__(self, procs: list[_FakeProcess], disks=None, conns=None, deny_conns: bool = False):
        self._procs = {p.pid: p for p in procs}
        self._disks = disks or []
        self._conns = conns or []
        self._deny_conns = deny_conns

    def process_iter(self, attrs=None):
        return list(self._procs.values())

    def Process(self, pid: int):
        if pid not in self._procs:
            raise _FakeNoSuchProcess(pid)
        return self._procs[pid]

    def disk_partitions(self, all=False):
        return [SimpleNamespace(device=d["device"], mountpoint=d["mount"], fstype=d["fstype"]) for d in self._disks]

    def disk_usage(self, mount: str):
        for d in self._disks:
            if d["mount"] == mount:
                return SimpleNamespace(total=d["total"], used=d["used"], free=d["free"], percent=d["percent"])
        raise OSError("missing")

    def net_connections(self, kind="inet"):
        if self._deny_conns:
            raise _FakeAccessDenied("denied")
        return list(self._conns)


class _FakeWin32Backend:
    available = True

    def __init__(self, windows: list[WindowInfo], monitors: list[MonitorRect]):
        self._windows = list(windows)
        self._monitors = list(monitors)
        self.focused: list[str] = []
        self.minimized: list[str] = []
        self.moved: list[tuple[str, int, int, int, int]] = []

    def get_monitors(self):
        return list(self._monitors)

    def list_windows(self):
        return list(self._windows)

    def focus_window(self, win: WindowInfo) -> bool:
        self.focused.append(win.wid)
        return True

    def minimize_window(self, win: WindowInfo) -> bool:
        self.minimized.append(win.wid)
        return True

    def maximize_window(self, win: WindowInfo) -> bool:
        return True

    def move_resize_window(self, win: WindowInfo, x: int, y: int, w: int, h: int) -> bool:
        self.moved.append((win.wid, x, y, w, h))
        return True


class TestDesktopControl(unittest.TestCase):
    def test_01_zero_llm_and_code_hygiene(self):
        forbidden_modules = (
            "llm_provider",
            "routerai",
            "gigachat",
            "openai",
            "project_brief_generator",
            "project_dispatcher",
        )
        targets = list(PKG_DIR.glob("*.py")) + [
            REPO_ROOT / "gui" / "widgets" / "desktop_action_card.py",
            Path(__file__),
        ]
        self.assertGreaterEqual(len(list(PKG_DIR.glob("*.py"))), 8)

        for path in targets:
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(path))
            if path.parent == PKG_DIR:
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            name_low = alias.name.lower()
                            for bad in forbidden_modules:
                                self.assertNotIn(bad, name_low, f"Forbidden import {alias.name} in {path}")
                    elif isinstance(node, ast.ImportFrom):
                        mod_low = str(node.module or "").lower()
                        for bad in forbidden_modules:
                            self.assertNotIn(bad, mod_low, f"Forbidden import {node.module} in {path}")
                self.assertNotIn("LLMProvider", src, f"LLMProvider reference in {path}")

            marker_re = r"\b(?:" + "TO" + "DO|" + "FIX" + "ME)\b"
            for line in src.splitlines():
                self.assertNotRegex(line, r"(^|\s)#", f"Comment found in {path}: {line}")
                self.assertNotRegex(line, marker_re, f"Marker found in {path}: {line}")
                if "://" not in line:
                    self.assertNotIn("\x2f\x2f", line, f"Double slash found in {path}: {line}")
                self.assertNotIn("\x2f*", line, f"Block comment found in {path}: {line}")

            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for default in list(node.args.defaults) + [d for d in node.args.kw_defaults if d is not None]:
                        self.assertNotIsInstance(
                            default,
                            (ast.List, ast.Dict, ast.Set),
                            f"Mutable default in {path}:{node.lineno}",
                        )

    def test_02_intent_parser_positive_and_negative(self):
        positives = [
            ("Кто жрёт память?", "top_processes", {"sort_by": "ram"}),
            ("топ процессов по cpu", "top_processes", {"sort_by": "cpu"}),
            ("Сколько места на диске?", "disk_usage", {}),
            ("Кто занимает порт 8080", "port_owner", {"port": 8080}),
            ("Покажи docker контейнеры", "docker_status", {}),
            ("Заверши процесс chrome", "kill_process", {"target": "chrome", "force": False}),
            ("Принудительно убей процесс pid 4242", "kill_process", {"target": "4242", "force": True}),
            ("Топ-10 самых тяжёлых файлов", "search_files", {"largest": True, "limit": 10}),
            ("Найди файлы pdf за последнюю неделю больше 5 мб", "search_files", {"extension": "pdf", "days": 7, "min_size_mb": 5.0}),
            ("Покажи последние 40 строк файла app.log", "read_file_tail", {"path": "app.log", "lines": 40}),
            ("Разбери загрузки", "organize_directory", {"target": "downloads"}),
            ("Разбери рабочий стол", "organize_directory", {"target": "desktop"}),
            ("Откати разбор загрузок", "undo_organize", {}),
            ("Включи режим кодинга", "apply_scene", {"scene": "coding"}),
            ("Чистый стол", "apply_scene", {"scene": "clean_desk"}),
            ("Список окон", "list_windows", {}),
            ("Переключись на окно firefox", "focus_window", {"query": "firefox"}),
            ("Разложи vscode и chrome", "tile_windows", {"left": "vscode", "right": "chrome"}),
            ("Перенеси окно firefox на второй монитор", "move_window_monitor", {"query": "firefox", "monitor_index": 1}),
            ("Поставь яркость экрана на 70%", "brightness_set", {"percent": 70}),
            ("Сделай экран темнее на 20", "brightness_adjust", {"delta": -20}),
            ("Переключи звук на наушники", "audio_switch", {"target": "headphones"}),
            ("Переведи аудио на колонки", "audio_switch", {"target": "speakers"}),
            ("Покажи устройства вывода звука", "audio_list", {}),
            ("Выключи микрофон", "mic_mute", {"muted": True}),
            ("Включи микрофон", "mic_mute", {"muted": False}),
            ("Не гаси экран 2 часа", "caffeine_on", {"minutes": 120}),
            ("Выключи кофеин", "caffeine_off", {}),
            ("Поставь видео в браузере на паузу", "media_control", {"command": "play_pause"}),
            ("Что играет в плеере", "media_control", {"command": "status"}),
            ("Покажи историю буфера обмена", "clipboard_history", {}),
            ("Верни предпоследнюю запись из буфера", "clipboard_restore", {"index": 2}),
            ("Отформатируй JSON из буфера", "clipboard_format_json", {}),
        ]
        for phrase, exp_action, exp_subset in positives:
            intent = parse_desktop_intent(phrase)
            self.assertIsNotNone(intent, f"Expected intent for: {phrase}")
            self.assertEqual(intent.action, exp_action, f"Wrong action for: {phrase}")
            for k, v in exp_subset.items():
                self.assertEqual(intent.params.get(k), v, f"Wrong param {k} for: {phrase}")

        negatives = [
            "Привет, как дела?",
            "Что такое оперативка?",
            "Сколько стоит RAM на 32 гб?",
            "Как работает docker под капотом?",
            "Объясни что такое порт 8080",
            "Создай проект телеграм-бота и передай в Antigravity",
            "Сделай скрипт парсера и отправь в Codex",
            "Поставь яркость света в комнате на 50%",
            "Сделай громкость 40",
            "Следующий трек",
            "Пауза",
            "Сдвинься влево",
            "Очисти корзину",
        ]
        for phrase in negatives:
            intent = parse_desktop_intent(phrase)
            self.assertIsNone(intent, f"False positive intent {intent} for: {phrase}")

    def test_03_safety_and_system_inspector(self):
        for bad_path in ("/", "/etc", "/etc/passwd", "/usr/bin", "/boot", "/sys", "/proc", "C:\\Windows", "C:\\Program Files"):
            blocked, _ = is_blocked_system_path(bad_path)
            self.assertTrue(blocked, f"Path should be blocked: {bad_path}")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            allowed_dir = root / "Downloads"
            allowed_dir.mkdir()

            ok_trav, _, _ = validate_organize_directory(str(allowed_dir) + "/../etc", allowed_dirs=[allowed_dir])
            self.assertFalse(ok_trav)
            ok_good, resolved, _ = validate_organize_directory(allowed_dir, allowed_dirs=[allowed_dir])
            self.assertTrue(ok_good)
            self.assertEqual(resolved, allowed_dir.resolve())

            for sens_name in (".env", ".env.production", "priv.pem", "server.key", "id_rsa", "id_ed25519", "my_secret.txt", "credentials.json", "pass.kdbx", "state.vscdb"):
                fp = allowed_dir / sens_name
                fp.write_text("dummy", encoding="utf-8")
                ok_r, _, reason = validate_readable_file(fp)
                self.assertFalse(ok_r, f"Sensitive file should be blocked: {sens_name}")
                self.assertTrue(bool(reason))

        secret_samples = [
            "sk-1234567890abcdef1234567890abcdef",
            "ghp_1234567890abcdefghijklmnopqrstuvwxyz",
            "glpat-abcdef1234567890xyz",
            "AIzaSyD-1234567890abcdefghijk12345678",
            "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc123456789",
            "-----BEGIN RSA PRIVATE KEY-----\nabc",
            "password=SuperSecretPassword123",
            "aB9xK2mQ7vR4zL8nP1wT5yC3fH6jD0sG9uE2",
        ]
        for s in secret_samples:
            flagged, _ = looks_like_secret(s)
            self.assertTrue(flagged, f"Secret not detected: {s}")
        self.assertFalse(looks_like_secret("Обычный текст заметки для буфера обмена")[0])
        self.assertFalse(looks_like_secret("https://github.com/RaccoonKa/Akira")[0])

        self.assertTrue(is_protected_process(1, "init")[0])
        self.assertTrue(is_protected_process(os.getpid(), "python")[0])
        self.assertTrue(is_protected_process(os.getppid(), "bash")[0])
        self.assertTrue(is_protected_process(5555, "systemd")[0])
        self.assertTrue(is_protected_process(5556, "explorer.exe")[0])
        self.assertFalse(is_protected_process(99999, "chrome", own_pid=100, parent_pid=99)[0])

        p1 = _FakeProcess(2001, "chrome", rss_mb=850.0, cpu=12.0)
        p2 = _FakeProcess(2002, "python3", rss_mb=320.0, cpu=68.5, refuse_terminate=True)
        fake_ps = _FakePsutil(
            procs=[p1, p2],
            disks=[
                {"device": "/dev/loop0", "mount": "/snap/core", "fstype": "squashfs", "total": 100, "used": 100, "free": 0, "percent": 100.0},
                {"device": "/dev/nvme0n1p2", "mount": "/", "fstype": "ext4", "total": 500 * 1024**3, "used": 200 * 1024**3, "free": 300 * 1024**3, "percent": 40.0},
            ],
            conns=[SimpleNamespace(laddr=SimpleNamespace(ip="127.0.0.1", port=8080), pid=2002, status="LISTEN")],
        )

        ram_res = get_top_processes("ram", psutil_mod=fake_ps)
        self.assertTrue(ram_res.ok)
        self.assertEqual(ram_res.details["processes"][0]["name"], "chrome")

        cpu_res = get_top_processes("cpu", psutil_mod=fake_ps, sample_delay=0.0)
        self.assertTrue(cpu_res.ok)
        self.assertEqual(cpu_res.details["processes"][0]["name"], "python3")

        disk_res = get_disk_usage(psutil_mod=fake_ps)
        self.assertTrue(disk_res.ok)
        self.assertEqual(len(disk_res.details["disks"]), 1)

        port_res = find_port_owner(8080, psutil_mod=fake_ps)
        self.assertTrue(port_res.ok)
        self.assertEqual(port_res.details["matches"][0]["name"], "python3")

        denied_ps = _FakePsutil(procs=[], deny_conns=True)
        denied_res = find_port_owner(8080, psutil_mod=denied_ps)
        self.assertFalse(denied_res.ok)
        self.assertEqual(denied_res.status, "unavailable")

        docker_res = get_docker_status(which_fn=lambda _b: None)
        self.assertFalse(docker_res.ok)
        self.assertEqual(docker_res.status, "unavailable")

        plan = prepare_kill_process("chrome", psutil_mod=fake_ps, own_pid=100, parent_pid=99)
        self.assertIsInstance(plan, ConfirmationPlan)
        self.assertEqual(plan.risk_level, RiskLevel.RED)
        self.assertFalse(p1.terminated)

        reuse_res = execute_kill_process(2001, "firefox", psutil_mod=fake_ps, own_pid=100, parent_pid=99)
        self.assertFalse(reuse_res.ok)
        self.assertFalse(p1.terminated)

        ok_kill = execute_kill_process(2001, "chrome", psutil_mod=fake_ps, own_pid=100, parent_pid=99)
        self.assertTrue(ok_kill.ok)
        self.assertTrue(p1.terminated)

        soft_timeout = execute_kill_process(2002, "python3", force=False, psutil_mod=fake_ps, own_pid=100, parent_pid=99)
        self.assertFalse(soft_timeout.ok)
        self.assertFalse(p2.killed)

        force_kill = execute_kill_process(2002, "python3", force=True, psutil_mod=fake_ps, own_pid=100, parent_pid=99)
        self.assertTrue(force_kill.ok)
        self.assertTrue(p2.killed)

    def test_04_file_manager_search_tail_and_plan_apply_undo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dl = root / "Downloads"
            dl.mkdir()
            (dl / ".git").mkdir()
            (dl / ".git" / "ignored.log").write_text("git", encoding="utf-8")
            (dl / "node_modules").mkdir()
            (dl / "node_modules" / "big.txt").write_bytes(b"x" * 50000)
            (dl / ".venv").mkdir()
            (dl / ".venv" / "venv.txt").write_text("venv", encoding="utf-8")

            (dl / "report.pdf").write_bytes(b"%PDF" + b"a" * 4000)
            (dl / "photo.png").write_bytes(b"PNG" + b"b" * 2000)
            (dl / "archive.zip").write_bytes(b"PK" + b"c" * 9000)
            (dl / ".hidden.txt").write_text("hidden", encoding="utf-8")
            (dl / "partial.crdownload").write_text("wip", encoding="utf-8")

            existing_docs = dl / "Документы"
            existing_docs.mkdir()
            (existing_docs / "report.pdf").write_text("EXISTING_KEEP", encoding="utf-8")

            log_file = dl / "app.log"
            log_file.write_text("\n".join(f"line-{i}" for i in range(1, 101)), encoding="utf-8")

            search_res = search_files(extension="pdf", search_roots=[dl])
            self.assertTrue(search_res.ok)
            names = [f["name"] for f in search_res.details["files"]]
            self.assertIn("report.pdf", names)
            self.assertNotIn("ignored.log", names)

            largest_res = search_files(largest=True, limit=3, search_roots=[dl])
            self.assertTrue(largest_res.ok)
            self.assertEqual(largest_res.details["files"][0]["name"], "archive.zip")

            tail_res = read_text_file_tail(str(log_file), lines=10)
            self.assertTrue(tail_res.ok)
            self.assertEqual(tail_res.details["lines_count"], 10)
            self.assertIn("line-100", tail_res.details["content"])
            self.assertNotIn("line-1\n", tail_res.details["content"])

            cfg = {"allowed_organize_dirs": [str(dl)], "confirmation_ttl_sec": 300}
            plan = plan_organize_directory(str(dl), config=cfg)
            self.assertIsInstance(plan, ConfirmationPlan)
            self.assertEqual(plan.risk_level, RiskLevel.YELLOW)

            journal = root / "undo.json"
            apply_res = apply_organize_plan(plan.payload, journal_path=journal)
            self.assertTrue(apply_res.ok)
            self.assertTrue(apply_res.undo_available)

            self.assertEqual((existing_docs / "report.pdf").read_text(encoding="utf-8"), "EXISTING_KEEP")
            self.assertTrue((existing_docs / "report (1).pdf").exists())
            self.assertTrue((dl / "Картинки" / "photo.png").exists())
            self.assertTrue((dl / "Архивы" / "archive.zip").exists())
            self.assertTrue((dl / ".hidden.txt").exists())
            self.assertTrue((dl / "partial.crdownload").exists())

            undo_res = undo_last_organize(journal_path=journal)
            self.assertTrue(undo_res.ok)
            self.assertTrue((dl / "report.pdf").exists())
            self.assertTrue((dl / "photo.png").exists())
            self.assertTrue((dl / "archive.zip").exists())
            self.assertEqual((existing_docs / "report.pdf").read_text(encoding="utf-8"), "EXISTING_KEEP")

    def test_05_window_scenes_and_system_toggles(self):
        wayland_res = list_windows(os_platform="linux", env={"XDG_SESSION_TYPE": "wayland"}, which_fn=lambda _b: "/usr/bin/wmctrl")
        self.assertFalse(wayland_res.ok)
        self.assertEqual(wayland_res.status, "unavailable")

        wmctrl_calls: list[list[str]] = []

        def fake_x11_run(cmd, **_kwargs):
            wmctrl_calls.append(cmd)
            joined = " ".join(cmd)
            if "-lGp" in joined:
                out = (
                    "0x001 0 111 0 0 800 600 host Visual Studio Code - Akira\n"
                    "0x002 0 112 0 0 800 600 host Mozilla Firefox\n"
                    "0x003 0 113 0 0 500 500 host Telegram Desktop\n"
                    "0x004 0 114 0 0 400 400 host Akira Assistant\n"
                )
                return SimpleNamespace(returncode=0, stdout=out, stderr="")
            if "-d" in joined:
                return SimpleNamespace(returncode=0, stdout="0  * DG: 3840x1080  VP: 0,0  WA: 0,0 1920x1040  Workspace 1\n", stderr="")
            if "--query" in joined:
                out = "DP-1 connected primary 1920x1080+0+0\nHDMI-1 connected 1920x1080+1920+0\n"
                return SimpleNamespace(returncode=0, stdout=out, stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        x11_env = {"XDG_SESSION_TYPE": "x11"}
        x11_which = lambda name: f"/usr/bin/{name}" if name in ("wmctrl", "xdotool", "xrandr") else None

        scene_res = apply_scene("coding", os_platform="linux", env=x11_env, which_fn=x11_which, run_fn=fake_x11_run)
        self.assertTrue(scene_res.ok)
        self.assertEqual(scene_res.details["minimized"], 1)
        self.assertEqual(len(scene_res.details["placed"]), 2)

        mon_res = move_window_to_monitor("firefox", 1, os_platform="linux", env=x11_env, which_fn=x11_which, run_fn=fake_x11_run)
        self.assertTrue(mon_res.ok)

        win_backend = _FakeWin32Backend(
            windows=[
                WindowInfo(wid="101", title="Visual Studio Code"),
                WindowInfo(wid="102", title="Google Chrome"),
                WindowInfo(wid="103", title="Notepad"),
            ],
            monitors=[MonitorRect("m1", 0, 0, 1920, 1040, True)],
        )
        win_tile = tile_two_windows(["Code"], ["Chrome"], os_platform="win32", win32_backend=win_backend)
        self.assertTrue(win_tile.ok)
        self.assertEqual(len(win_backend.moved), 2)

        b_set = set_brightness(65, os_platform="linux", env=x11_env, which_fn=lambda n: "/usr/bin/brightnessctl" if n == "brightnessctl" else None, run_fn=lambda c, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
        self.assertTrue(b_set.ok)
        b_unavail = get_brightness(os_platform="linux", env={"XDG_SESSION_TYPE": "wayland"}, which_fn=lambda _n: None)
        self.assertEqual(b_unavail.status, "unavailable")

        pactl_cmds: list[list[str]] = []

        def fake_pactl_run(cmd, **_kwargs):
            pactl_cmds.append(cmd)
            joined = " ".join(cmd)
            if "get-default-sink" in joined:
                return SimpleNamespace(returncode=0, stdout="alsa_output.analog-stereo\n", stderr="")
            if "list short sinks" in joined:
                return SimpleNamespace(returncode=0, stdout="1\talsa_output.analog-stereo\n2\talsa_output.usb-headset\n", stderr="")
            if "list short sink-inputs" in joined:
                return SimpleNamespace(returncode=0, stdout="42\t1\t0\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        aud_res = switch_audio_output(
            "headphones",
            os_platform="linux",
            which_fn=lambda n: "/usr/bin/pactl" if n == "pactl" else None,
            run_fn=fake_pactl_run,
        )
        self.assertTrue(aud_res.ok)
        self.assertEqual(aud_res.details["moved_inputs"], 1)

        win_aud_unavail = switch_audio_output("headphones", os_platform="win32", which_fn=lambda _n: None)
        self.assertEqual(win_aud_unavail.status, "unavailable")

        mic_res = set_mic_mute(True, os_platform="linux", which_fn=lambda n: "/usr/bin/wpctl" if n == "wpctl" else None, run_fn=lambda c, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
        self.assertTrue(mic_res.ok)

        fake_proc = SimpleNamespace(terminated=False, killed=False)
        fake_proc.terminate = lambda: setattr(fake_proc, "terminated", True)
        fake_proc.wait = lambda timeout=1.5: 0
        fake_proc.kill = lambda: setattr(fake_proc, "killed", True)

        caf_on = start_caffeine(
            minutes=10,
            os_platform="linux",
            which_fn=lambda n: "/usr/bin/systemd-inhibit" if n == "systemd-inhibit" else None,
            popen_fn=lambda *_a, **_kw: fake_proc,
        )
        self.assertTrue(caf_on.ok)
        caf_off = stop_caffeine()
        self.assertTrue(caf_off.ok)
        self.assertTrue(fake_proc.terminated)

        win_states: list[int] = []
        caf_win = start_caffeine(minutes=5, os_platform="win32", kernel32_setter=lambda flags: (win_states.append(flags) or 1))
        self.assertTrue(caf_win.ok)
        stop_caffeine()
        self.assertEqual(len(win_states), 2)

        med_unavail = media_control("play_pause", os_platform="linux", which_fn=lambda _n: None)
        self.assertEqual(med_unavail.status, "unavailable")
        sent_vks: list[int] = []
        med_win = media_control("next", os_platform="win32", win_key_sender=lambda vk: (sent_vks.append(vk) or True))
        self.assertTrue(med_win.ok)
        self.assertEqual(sent_vks, [0xB0])

    def test_06_clipboard_tools_ram_history_and_json(self):
        hist = InMemoryClipboardHistory(max_items=15, max_chars=50000)
        self.assertEqual(hist.record("")[0], False)
        self.assertEqual(hist.record("sk-1234567890abcdef1234567890abcdef")[0], False)
        self.assertEqual(hist.record("x" * 60000)[0], False)

        for i in range(1, 20):
            ok, _ = hist.record(f"note-{i}")
            self.assertTrue(ok)
        self.assertEqual(len(hist.items()), 15)
        self.assertEqual(hist.items()[0], "note-19")
        self.assertEqual(hist.record("note-19")[1], "duplicate")

        written: list[str] = []
        rest_res = hist.restore_item_result(2, qt_clipboard_fn=lambda txt: (written.append(txt) or True))
        self.assertTrue(rest_res.ok)
        self.assertEqual(written[-1], "note-18")
        self.assertEqual(hist.record("note-18")[1], "self_write")

        fmt_ok = hist.format_json_result(current_text='{"a":1,"b":[2,3]}', qt_clipboard_fn=lambda txt: (written.append(txt) or True))
        self.assertTrue(fmt_ok.ok)
        self.assertEqual(json.loads(written[-1]), {"a": 1, "b": [2, 3]})
        self.assertIn("\n", written[-1])

        fmt_bad = hist.format_json_result(current_text="{bad json", qt_clipboard_fn=lambda _t: True)
        self.assertFalse(fmt_bad.ok)
        self.assertEqual(fmt_bad.status, "error")

    def test_07_confirmation_plan_ttl_onetime_and_ui_card(self):
        disp = DesktopControlDispatcher()
        p = _FakeProcess(7777, "sleepy", rss_mb=100.0, cpu=1.0)
        fake_ps = _FakePsutil(procs=[p])

        plan = ConfirmationPlan(
            plan_id="plan-exp",
            action="kill_process",
            risk_level=RiskLevel.RED,
            title="Завершить sleepy?",
            preview_lines=["Процесс: sleepy", "PID: 7777"],
            payload={"pid": 7777, "expected_name": "sleepy", "force": False},
            expires_at=time.time() - 1.0,
        )
        disp.register_plan(plan)
        exp_res = disp.execute_confirmed_plan("plan-exp", psutil_mod=fake_ps)
        self.assertFalse(exp_res.ok)
        self.assertEqual(exp_res.status, "cancelled")
        self.assertFalse(p.terminated)

        live_plan = ConfirmationPlan(
            plan_id="plan-once",
            action="kill_process",
            risk_level=RiskLevel.RED,
            title="Завершить sleepy?",
            preview_lines=["Процесс: sleepy", "PID: 7777"],
            payload={"pid": 7777, "expected_name": "sleepy", "force": False},
            expires_at=time.time() + 300.0,
        )
        disp.register_plan(live_plan)
        first = disp.execute_confirmed_plan("plan-once", psutil_mod=fake_ps)
        self.assertTrue(first.ok)
        self.assertTrue(p.terminated)

        second = disp.execute_confirmed_plan("plan-once", psutil_mod=fake_ps)
        self.assertFalse(second.ok)

        cancel_plan = ConfirmationPlan(
            plan_id="plan-cancel",
            action="kill_process",
            risk_level=RiskLevel.RED,
            title="Завершить sleepy?",
            preview_lines=["Процесс: sleepy", "PID: 7777"],
            payload={"pid": 7777, "expected_name": "sleepy", "force": False},
            expires_at=time.time() + 300.0,
        )
        disp.register_plan(cancel_plan)
        c_res = disp.cancel_plan("plan-cancel")
        self.assertEqual(c_res.status, "cancelled")
        self.assertFalse(disp.execute_confirmed_plan("plan-cancel", psutil_mod=fake_ps).ok)

        from PyQt6.QtWidgets import QApplication
        from gui.widgets.desktop_action_card import DesktopActionCard

        app = QApplication.instance() or QApplication(sys.argv)
        self.assertIsNotNone(app)
        for level in (RiskLevel.YELLOW, RiskLevel.RED):
            for theme in ("dark", "light"):
                card = DesktopActionCard(
                    ConfirmationPlan(
                        plan_id=f"ui-{level.value}-{theme}",
                        action="organize_directory" if level == RiskLevel.YELLOW else "kill_process",
                        risk_level=level,
                        title="Test Plan",
                        preview_lines=["Line 1", "Line 2"],
                        payload={},
                        expires_at=time.time() + 300.0,
                    ),
                    theme=theme,
                )
                self.assertEqual(card.btn_confirm.text(), "Завершить" if level == RiskLevel.RED else "Применить")
                card.deleteLater()

        cw_lines = len((REPO_ROOT / "gui" / "windows" / "chat_window.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(cw_lines, 3500, f"chat_window.py exceeded 3500 lines: {cw_lines}")


if __name__ == "__main__":
    unittest.main()
