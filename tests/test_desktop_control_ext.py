import ast
import json
import os
from pathlib import Path
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from services.desktop_control.file_tools import (
    convert_images,
    find_duplicate_files,
    merge_images_to_pdf,
    pack_archive,
    unpack_archive,
)
from services.desktop_control.intent_parser import parse_desktop_intent
from services.desktop_control.models import RiskLevel
from services.desktop_control.window_hotkeys import (
    KEYEVENTF_KEYUP,
    VK_0,
    VK_CONTROL,
    VK_D,
    VK_F11,
    VK_LWIN,
    VK_OEM_MINUS,
    VK_OEM_PLUS,
    VK_SHIFT,
    VK_T,
    send_active_window_hotkey,
    send_win32_key_combo,
)
from services.desktop_control.window_scenes import create_new_workspace

REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = REPO_ROOT / "services" / "desktop_control"


class _FakeWin32HotkeyBackend:
    available = True

    def __init__(self, fg_pid: int, other_window: tuple[bool, str] = (True, "Mozilla Firefox")):
        self.fg_pid = fg_pid
        self.other_window = other_window
        self.focused_other = False
        self.combos: list[tuple[int, ...]] = []

    def get_foreground_pid(self) -> int:
        return self.fg_pid

    def focus_other_top_window(self, own_pid: int) -> tuple[bool, str]:
        self.focused_other = True
        return self.other_window

    def send_combo(self, vk_codes: tuple[int, ...]) -> bool:
        self.combos.append(tuple(vk_codes))
        return True


class TestDesktopControlExtended(unittest.TestCase):
    def test_01_zero_llm_and_code_hygiene_and_chat_window_untouched(self):
        forbidden_modules = (
            "llm_provider",
            "routerai",
            "gigachat",
            "openai",
            "project_brief_generator",
            "project_dispatcher",
        )
        targets = list(PKG_DIR.glob("*.py")) + [Path(__file__)]
        marker_re = r"\b(?:" + "TO" + "DO|" + "FIX" + "ME)\b"

        for path in targets:
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(path))
            imported: dict[str, int] = {}
            used: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        name = alias.asname or alias.name.split(".")[0]
                        imported[name] = node.lineno
                        if path.parent == PKG_DIR:
                            for bad in forbidden_modules:
                                self.assertNotIn(bad, alias.name.lower(), f"Forbidden import in {path}")
                elif isinstance(node, ast.ImportFrom):
                    mod_low = str(node.module or "").lower()
                    if path.parent == PKG_DIR:
                        for bad in forbidden_modules:
                            self.assertNotIn(bad, mod_low, f"Forbidden import in {path}")
                    for alias in node.names:
                        if alias.name != "*":
                            imported[alias.asname or alias.name] = node.lineno
                elif isinstance(node, ast.Name):
                    used.add(node.id)
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for default in list(node.args.defaults) + [d for d in node.args.kw_defaults if d is not None]:
                        self.assertNotIsInstance(default, (ast.List, ast.Dict, ast.Set), f"B006 in {path}:{node.lineno}")

            if path.name != "__init__.py":
                unused = [k for k in imported if k not in used]
                self.assertEqual(unused, [], f"Unused imports in {path}: {unused}")

            if path.parent == PKG_DIR:
                self.assertNotIn("LLMProvider", src)

            for line in src.splitlines():
                self.assertNotRegex(line, r"(^|\s)#", f"Comment found in {path}: {line}")
                self.assertNotRegex(line, marker_re, f"Marker found in {path}: {line}")
                if "://" not in line:
                    self.assertNotIn("\x2f\x2f", line, f"Double slash found in {path}: {line}")
                self.assertNotIn("\x2f*", line, f"Block comment found in {path}: {line}")

        cw_lines = len((REPO_ROOT / "gui" / "windows" / "chat_window.py").read_text(encoding="utf-8").splitlines())
        self.assertLess(cw_lines, 3500)

    def test_02_new_workspace_x11_gnome_static_wayland_and_win32(self):
        wl_calls: list[list[str]] = []
        wl_res = create_new_workspace(
            os_platform="linux",
            env={"XDG_SESSION_TYPE": "wayland"},
            which_fn=lambda n: f"/usr/bin/{n}",
            run_fn=lambda c, **k: (wl_calls.append(c) or SimpleNamespace(returncode=0, stdout="", stderr="")),
        )
        self.assertFalse(wl_res.ok)
        self.assertEqual(wl_res.status, "unavailable")
        self.assertEqual(wl_calls, [])

        gnome_cmds: list[list[str]] = []

        def fake_gnome_run(cmd, **_kwargs):
            gnome_cmds.append(cmd)
            joined = " ".join(cmd)
            if "dynamic-workspaces" in joined:
                return SimpleNamespace(returncode=0, stdout="true\n", stderr="")
            if "-d" in joined:
                return SimpleNamespace(returncode=0, stdout="0 * DG: 1920x1080 VP: 0,0 WA: 0,0 1920x1040 WS1\n1 - DG: 1920x1080 VP: N/A WA: 0,0 1920x1040 WS2\n", stderr="")
            if "-l" in joined:
                return SimpleNamespace(returncode=0, stdout="0x001 0 host Firefox\n0x002 -1 host Panel\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        gn_res = create_new_workspace(
            os_platform="linux",
            env={"XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"},
            which_fn=lambda n: f"/usr/bin/{n}" if n in ("wmctrl", "gsettings") else None,
            run_fn=fake_gnome_run,
        )
        self.assertTrue(gn_res.ok)
        self.assertTrue(gn_res.details["reused_empty_tail"])
        self.assertEqual(gn_res.details["workspace_index"], 1)
        self.assertFalse(any("-n" in c for c in gnome_cmds))
        self.assertTrue(any("-s" in c and "1" in c for c in gnome_cmds))

        static_count = {"n": 2}
        static_cmds: list[list[str]] = []

        def fake_static_run(cmd, **_kwargs):
            static_cmds.append(cmd)
            joined = " ".join(cmd)
            if "-n" in joined:
                static_count["n"] = int(cmd[-1])
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if "-d" in joined:
                lines = [
                    f"{i} {'*' if i == 0 else '-'} DG: 1920x1080 VP: 0,0 WA: 0,0 1920x1036 WS{i + 1}"
                    for i in range(static_count["n"])
                ]
                return SimpleNamespace(returncode=0, stdout="\n".join(lines) + "\n", stderr="")
            if "-l" in joined:
                return SimpleNamespace(returncode=0, stdout="0x001 0 host Code\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        st_res = create_new_workspace(
            os_platform="linux",
            env={"XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": "X-Cinnamon"},
            which_fn=lambda n: f"/usr/bin/{n}" if n in ("wmctrl", "gsettings") else None,
            run_fn=fake_static_run,
        )
        self.assertTrue(st_res.ok)
        self.assertEqual(st_res.details["workspace_index"], 2)
        self.assertEqual(st_res.details["workspace_count"], 3)
        self.assertTrue(any("-n" in c and "3" in c for c in static_cmds))
        self.assertTrue(any("-s" in c and "2" in c for c in static_cmds))

        win_events: list[tuple[int, int]] = []
        win_res = create_new_workspace(
            os_platform="win32",
            win_key_event_fn=lambda vk, _s, flags, _e: win_events.append((vk, flags)),
        )
        self.assertTrue(win_res.ok)
        self.assertEqual(
            win_events,
            [
                (VK_CONTROL, 0),
                (VK_LWIN, 0),
                (VK_D, 0),
                (VK_D, KEYEVENTF_KEYUP),
                (VK_LWIN, KEYEVENTF_KEYUP),
                (VK_CONTROL, KEYEVENTF_KEYUP),
            ],
        )

        fail_events: list[tuple[int, int]] = []

        def flaky_sender(vk, _s, flags, _e):
            fail_events.append((vk, flags))
            if vk == VK_D and flags == 0:
                raise RuntimeError("injected send failure")

        self.assertFalse(send_win32_key_combo((VK_CONTROL, VK_LWIN, VK_D), key_event_fn=flaky_sender))
        self.assertIn((VK_LWIN, KEYEVENTF_KEYUP), fail_events)
        self.assertIn((VK_CONTROL, KEYEVENTF_KEYUP), fail_events)

    def test_03_archives_pack_unpack_security_and_collisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dl = root / "Downloads"
            dl.mkdir()
            src_dir = dl / "bundle"
            src_dir.mkdir()
            (src_dir / "hello.txt").write_text("hello world", encoding="utf-8")
            (src_dir / ".env").write_text("SECRET=1", encoding="utf-8")
            (src_dir / "server.key").write_text("PRIVATE", encoding="utf-8")
            (src_dir / ".git").mkdir()
            (src_dir / ".git" / "config").write_text("git", encoding="utf-8")

            pack_zip = pack_archive(str(src_dir), "zip", allowed_dirs=[dl])
            self.assertTrue(pack_zip.ok)
            self.assertEqual(pack_zip.details["skipped_sensitive"], 2)
            self.assertEqual(pack_zip.details["files_packed"], 1)
            zip_path = Path(pack_zip.details["archive_path"])
            self.assertTrue(zip_path.exists())

            pack_zip_2 = pack_archive(str(src_dir), "zip", allowed_dirs=[dl])
            self.assertTrue(pack_zip_2.ok)
            self.assertNotEqual(pack_zip_2.details["archive_path"], str(zip_path))
            self.assertIn("(1)", Path(pack_zip_2.details["archive_path"]).name)

            unpack_zip = unpack_archive(str(zip_path), allowed_dirs=[dl])
            self.assertTrue(unpack_zip.ok)
            dest_zip = Path(unpack_zip.details["dest_dir"])
            self.assertTrue((dest_zip / "bundle" / "hello.txt").exists())
            self.assertFalse((dest_zip / "bundle" / ".env").exists())
            self.assertTrue(zip_path.exists())

            pack_tar = pack_archive(str(src_dir), "tar.gz", allowed_dirs=[dl])
            self.assertTrue(pack_tar.ok)
            tar_path = Path(pack_tar.details["archive_path"])
            unpack_tar = unpack_archive(str(tar_path), allowed_dirs=[dl])
            self.assertTrue(unpack_tar.ok)
            self.assertTrue((Path(unpack_tar.details["dest_dir"]) / "bundle" / "hello.txt").exists())

            slip_zip = dl / "slip.zip"
            with zipfile.ZipFile(slip_zip, "w") as zf:
                zf.writestr("../escape.txt", "bad")
            res_slip = unpack_archive(str(slip_zip), allowed_dirs=[dl])
            self.assertFalse(res_slip.ok)
            self.assertFalse((dl / "escape.txt").exists())
            self.assertFalse((dl / "slip").exists())

            abs_zip = dl / "abs.zip"
            with zipfile.ZipFile(abs_zip, "w") as zf:
                zf.writestr("/etc/evil.txt", "bad")
            self.assertFalse(unpack_archive(str(abs_zip), allowed_dirs=[dl]).ok)

            slip_tar = dl / "slip.tar.gz"
            with tarfile.open(slip_tar, "w:gz") as tf:
                ti = tarfile.TarInfo(name="link_out")
                ti.type = tarfile.SYMTYPE
                ti.linkname = "/etc/passwd"
                tf.addfile(ti)
            res_tar_sym = unpack_archive(str(slip_tar), allowed_dirs=[dl])
            self.assertFalse(res_tar_sym.ok)
            self.assertIn("Tar Slip", res_tar_sym.summary)

            cfg_file = root / "tiny_cfg.json"
            cfg_file.write_text(json.dumps({"allowed_file_tool_dirs": [str(dl)], "archive_max_bytes": 512, "archive_max_files": 5}), encoding="utf-8")
            bomb_zip = dl / "bomb.zip"
            with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("big.txt", "A" * 4096)
            res_bomb = unpack_archive(str(bomb_zip), config_path=cfg_file, allowed_dirs=[dl])
            self.assertFalse(res_bomb.ok)
            self.assertIn("Zip Bomb", res_bomb.summary)

    def test_04_sha256_duplicates_and_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dl = root / "Downloads"
            dl.mkdir()
            prefix = b"P" * 70000
            (dl / "dup_a.bin").write_bytes(prefix + b"TAIL_ONE")
            (dl / "dup_b.bin").write_bytes(prefix + b"TAIL_ONE")
            (dl / "same_prefix_diff_tail.bin").write_bytes(prefix + b"TAIL_TWO")
            (dl / "empty_1.txt").write_bytes(b"")
            (dl / "empty_2.txt").write_bytes(b"")
            (dl / ".hidden_1").write_bytes(b"hidden_dup")
            (dl / ".hidden_2").write_bytes(b"hidden_dup")
            (dl / "dl1.part").write_bytes(b"partial_dup")
            (dl / "dl2.part").write_bytes(b"partial_dup")
            try:
                os.symlink(dl / "dup_a.bin", dl / "dup_link.bin")
            except OSError:
                pass

            res = find_duplicate_files(scan_dirs=[dl], allowed_dirs=[dl])
            self.assertTrue(res.ok)
            self.assertEqual(res.risk_level, RiskLevel.GREEN)
            self.assertEqual(res.details["groups_count"], 1)
            self.assertEqual(res.details["extra_copies"], 1)
            paths = res.details["groups"][0]["paths"]
            self.assertEqual(len(paths), 2)
            self.assertTrue(all(Path(p).exists() for p in paths))
            self.assertTrue((dl / "same_prefix_diff_tail.bin").exists())

    def test_05_pillow_convert_pdf_natural_sort_and_missing_pillow(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pics = root / "Pictures"
            pics.mkdir()

            rgba_png = pics / "alpha.png"
            Image.new("RGBA", (32, 32), (255, 0, 0, 128)).save(rgba_png, "PNG")

            conv_jpg = convert_images(str(rgba_png), "jpg", allowed_dirs=[pics])
            self.assertTrue(conv_jpg.ok)
            jpg_out = Path(conv_jpg.details["converted"][0])
            self.assertTrue(jpg_out.exists())
            self.assertTrue(rgba_png.exists())
            with Image.open(jpg_out) as im:
                self.assertEqual(im.mode, "RGB")

            conv_webp = convert_images(str(jpg_out), "webp", allowed_dirs=[pics])
            self.assertTrue(conv_webp.ok)
            webp_out = Path(conv_webp.details["converted"][0])
            self.assertTrue(webp_out.exists())

            conv_png = convert_images(str(webp_out), "png", allowed_dirs=[pics])
            self.assertTrue(conv_png.ok)
            self.assertIn("(1)", Path(conv_png.details["converted"][0]).name)

            anim_webp = pics / "anim.webp"
            f1 = Image.new("RGB", (16, 16), (10, 20, 30))
            f2 = Image.new("RGB", (16, 16), (40, 50, 60))
            f1.save(anim_webp, "WEBP", save_all=True, append_images=[f2], duration=100, loop=0)
            anim_res = convert_images(str(anim_webp), "png", allowed_dirs=[pics])
            self.assertTrue(anim_res.ok)
            self.assertTrue(len(anim_res.details["warnings"]) >= 1)

            scan_dir = pics / "scans"
            scan_dir.mkdir()
            for name in ("page_10.png", "page_2.png", "page_1.webp"):
                fmt = "WEBP" if name.endswith(".webp") else "PNG"
                Image.new("RGBA", (40, 40), (0, 120, 255, 200)).save(scan_dir / name, fmt)

            pdf_res = merge_images_to_pdf(str(scan_dir), allowed_dirs=[pics])
            self.assertTrue(pdf_res.ok)
            self.assertEqual(pdf_res.details["source_order"], ["page_1.webp", "page_2.png", "page_10.png"])
            pdf_path = Path(pdf_res.details["pdf_path"])
            self.assertTrue(pdf_path.exists())
            self.assertTrue(pdf_path.read_bytes().startswith(b"%PDF"))

            pdf_res_2 = merge_images_to_pdf(str(scan_dir), allowed_dirs=[pics])
            self.assertTrue(pdf_res_2.ok)
            self.assertNotEqual(pdf_res_2.details["pdf_path"], str(pdf_path))

            with patch("services.desktop_control.file_tools._load_pillow", return_value=(None, None)):
                no_pil_conv = convert_images(str(rgba_png), "jpg", allowed_dirs=[pics])
                self.assertFalse(no_pil_conv.ok)
                self.assertEqual(no_pil_conv.status, "unavailable")
                no_pil_pdf = merge_images_to_pdf(str(scan_dir), allowed_dirs=[pics])
                self.assertFalse(no_pil_pdf.ok)
                self.assertEqual(no_pil_pdf.status, "unavailable")

    def test_06_active_window_hotkeys_x11_wayland_and_win32(self):
        wl_calls: list[list[str]] = []
        wl_res = send_active_window_hotkey(
            "reopen_tab",
            os_platform="linux",
            env={"XDG_SESSION_TYPE": "wayland"},
            which_fn=lambda n: f"/usr/bin/{n}",
            run_fn=lambda c, **k: (wl_calls.append(c) or SimpleNamespace(returncode=0, stdout="", stderr="")),
        )
        self.assertFalse(wl_res.ok)
        self.assertEqual(wl_res.status, "unavailable")
        self.assertEqual(wl_calls, [])

        x11_cmds: list[list[str]] = []

        def fake_x11_akira_focused(cmd, **_kwargs):
            x11_cmds.append(cmd)
            joined = " ".join(cmd)
            if "getactivewindow" in joined:
                return SimpleNamespace(returncode=0, stdout="1001\n", stderr="")
            if "getwindowpid" in joined:
                return SimpleNamespace(returncode=0, stdout="5000\n", stderr="")
            if "-lGp" in joined:
                out = (
                    "0x001 0 5000 0 0 400 400 host Akira\n"
                    "0x002 0 6000 0 0 1200 800 host Mozilla Firefox\n"
                )
                return SimpleNamespace(returncode=0, stdout=out, stderr="")
            if "_NET_CLIENT_LIST_STACKING" in joined:
                return SimpleNamespace(returncode=0, stdout="_NET_CLIENT_LIST_STACKING(WINDOW): window id \x23 0x002, 0x001\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        x11_which = lambda n: f"/usr/bin/{n}" if n in ("xdotool", "wmctrl", "xprop") else None
        res_tab = send_active_window_hotkey(
            "reopen_tab",
            os_platform="linux",
            env={"XDG_SESSION_TYPE": "x11"},
            which_fn=x11_which,
            run_fn=fake_x11_akira_focused,
            own_pid=5000,
            focus_delay_sec=0.0,
        )
        self.assertTrue(res_tab.ok)
        self.assertEqual(res_tab.details["switched_window"], "Mozilla Firefox")
        self.assertTrue(any("ctrl+shift+t" in c for c in x11_cmds))

        x11_cmds.clear()
        res_zoom = send_active_window_hotkey(
            "zoom_in",
            steps=99,
            os_platform="linux",
            env={"XDG_SESSION_TYPE": "x11"},
            which_fn=x11_which,
            run_fn=fake_x11_akira_focused,
            own_pid=5000,
            focus_delay_sec=0.0,
        )
        self.assertTrue(res_zoom.ok)
        self.assertEqual(res_zoom.details["steps"], 5)
        self.assertEqual(sum(1 for c in x11_cmds if "ctrl+equal" in c), 5)

        def fake_only_akira(cmd, **_kwargs):
            joined = " ".join(cmd)
            if "getactivewindow" in joined:
                return SimpleNamespace(returncode=0, stdout="1001\n", stderr="")
            if "getwindowpid" in joined:
                return SimpleNamespace(returncode=0, stdout="5000\n", stderr="")
            if "-lGp" in joined:
                return SimpleNamespace(returncode=0, stdout="0x001 0 5000 0 0 400 400 host Akira\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        res_no_other = send_active_window_hotkey(
            "fullscreen",
            os_platform="linux",
            env={"XDG_SESSION_TYPE": "x11"},
            which_fn=lambda n: f"/usr/bin/{n}" if n in ("xdotool", "wmctrl") else None,
            run_fn=fake_only_akira,
            own_pid=5000,
            focus_delay_sec=0.0,
        )
        self.assertFalse(res_no_other.ok)

        win_be = _FakeWin32HotkeyBackend(fg_pid=777, other_window=(True, "Google Chrome"))
        for act_name, exp_vk in (
            ("reopen_tab", (VK_CONTROL, VK_SHIFT, VK_T)),
            ("fullscreen", (VK_F11,)),
            ("zoom_in", (VK_CONTROL, VK_OEM_PLUS)),
            ("zoom_out", (VK_CONTROL, VK_OEM_MINUS)),
            ("zoom_reset", (VK_CONTROL, VK_0)),
        ):
            win_be.combos.clear()
            r = send_active_window_hotkey(act_name, steps=1, os_platform="win32", own_pid=777, focus_delay_sec=0.0, win32_backend=win_be)
            self.assertTrue(r.ok)
            self.assertTrue(win_be.focused_other)
            self.assertEqual(win_be.combos, [exp_vk])

    def test_07_intent_parser_extended_positives_and_negatives(self):
        positives = [
            ("Создай новый рабочий стол", "new_workspace", {}),
            ("Добавь рабочий стол", "new_workspace", {}),
            ("create new workspace", "new_workspace", {}),
            ("Верни закрытую вкладку", "active_hotkey", {"hotkey": "reopen_tab", "steps": 1}),
            ("Верни вкладку", "active_hotkey", {"hotkey": "reopen_tab", "steps": 1}),
            ("На весь экран", "active_hotkey", {"hotkey": "fullscreen", "steps": 1}),
            ("Выйди из полноэкранного режима", "active_hotkey", {"hotkey": "fullscreen", "steps": 1}),
            ("Увеличь масштаб на 2", "active_hotkey", {"hotkey": "zoom_in", "steps": 2}),
            ("Уменьши масштаб на 9", "active_hotkey", {"hotkey": "zoom_out", "steps": 5}),
            ("Сбрось масштаб", "active_hotkey", {"hotkey": "zoom_reset", "steps": 1}),
            ("Найди дубликаты в загрузках", "find_duplicates", {"target": "downloads"}),
            ("Найди точные дубликаты", "find_duplicates", {"target": ""}),
            ("Упакуй папку docs в tar.gz", "pack_archive", {"source": "docs", "archive_format": "tar.gz"}),
            ("Заархивируй загрузки в zip", "pack_archive", {"source": "downloads", "archive_format": "zip"}),
            ("Распакуй archive.zip", "unpack_archive", {"source": "archive.zip"}),
            ("Конвертируй photo.webp в png", "convert_images", {"source": "photo.webp", "target_format": "png"}),
            ("Склей картинки из папки scans в pdf", "merge_images_pdf", {"sources": "scans"}),
            ("Склей page_2.png и page_10.png в pdf", "merge_images_pdf", {"sources": ["page_2.png", "page_10.png"]}),
        ]
        for phrase, exp_action, exp_subset in positives:
            intent = parse_desktop_intent(phrase)
            self.assertIsNotNone(intent, f"Expected intent for: {phrase}")
            self.assertEqual(intent.action, exp_action, f"Wrong action for: {phrase}")
            for k, v in exp_subset.items():
                self.assertEqual(intent.params.get(k), v, f"Wrong param {k} for: {phrase}")

        negatives = [
            "Как склеить PDF из картинок?",
            "Что такое SHA-256?",
            "Как распаковать zip в терминале?",
            "Сделай громче",
            "Сделай видео громче",
            "Сделай новый проект",
            "Создай проект телеграм-бота в Antigravity",
            "Разверни видео на весь экран",
        ]
        for phrase in negatives:
            intent = parse_desktop_intent(phrase)
            self.assertIsNone(intent, f"False positive intent {intent} for: {phrase}")

        bright = parse_desktop_intent("Сделай экран темнее")
        self.assertIsNotNone(bright)
        self.assertEqual(bright.action, "brightness_adjust")


if __name__ == "__main__":
    unittest.main()
