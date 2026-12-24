import ast
import io
import json
import os
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class TestPersonaAppearanceCanon(unittest.TestCase):
    def test_01_appearance_wardrobe_and_french_cosmetics_in_default_prompt(self):
        from services.persona_provider import PersonaProvider

        with tempfile.TemporaryDirectory(prefix="akira_persona_canon_") as tmp:
            provider = PersonaProvider(cache_path=Path(tmp) / "missing.json")
            prompt = provider.build_system_prompt(
                cfg={"user_name": "Алексей", "user_gender": "male", "is_developer": False},
                git_author_string="Akira <akira@example.com>",
                allow_remote=False,
            )

            self.assertIn("### Внешность, стиль и любимая косметика", prompt)
            for expected in (
                "янтарные",
                "пепельно-бежевые кончики",
                "серёжки",
                "чёрное худи из мерча VK с рыжим котиком",
                "белой пижаме с чёрным котиком на груди",
                "зелёные глаза",
                "ароматом персика",
                "Embryolisse",
                "La Roche-Posay",
                "Nuxe Rêve de Miel",
                "Clarins Lip Comfort Oil",
                "YSL / Guerlain",
                "Chanel / Dior",
                "Bioderma",
                "Avène",
            ):
                self.assertIn(expected, prompt)

            low = prompt.lower()
            for forbidden in (
                "виртуальный образ",
                "цифровой аватар",
                "нет реального тела",
                "цифровой образ",
                "виртуальное тело",
            ):
                self.assertNotIn(forbidden, low)

    def test_02_hoodie_owner_phrasing_and_v10_format_safety(self):
        from services.persona_provider import (
            APPEARANCE_WARDROBE_COSMETICS_BLOCK,
            HOODIE_DEV_PHRASE,
            HOODIE_USER_PHRASE,
            PersonaProvider,
        )

        with tempfile.TemporaryDirectory(prefix="akira_persona_v10_") as tmp:
            cache_file = Path(tmp) / "persona_prompts.json"
            v10_payload = {
                "version": 10,
                "creator_section_dev": "Создатель: {user_name} ({gender_instruction})\n",
                "creator_section_user": "Пользователь: {user_name} ({gender_instruction})\n",
                "laugh_rule_dev": "- Смех dev",
                "laugh_rule_user": "- Смех user",
                "base_system_prompt": (
                    "Ты — {assistant_name}.\n{creator_section}{laugh_rule}\n"
                    'JSON пример: {"key": "val"}\n'
                    '--author="{git_author_string}"\n\n'
                    + APPEARANCE_WARDROBE_COSMETICS_BLOCK
                ),
            }
            cache_file.write_text(json.dumps(v10_payload, ensure_ascii=False), encoding="utf-8")

            provider = PersonaProvider(cache_path=cache_file)
            dev_prompt = provider.build_system_prompt(
                cfg={"user_name": "Свят", "user_gender": "male", "is_developer": True},
                git_author_string="Akira <akira@example.com>",
                allow_remote=False,
            )
            user_prompt = provider.build_system_prompt(
                cfg={"user_name": "Иван", "user_gender": "male", "is_developer": False},
                git_author_string="Akira <akira@example.com>",
                allow_remote=False,
            )

            self.assertIn(HOODIE_DEV_PHRASE, dev_prompt)
            self.assertNotIn(HOODIE_USER_PHRASE, dev_prompt)
            self.assertIn('{"key": "val"}', dev_prompt)

            self.assertIn(HOODIE_USER_PHRASE, user_prompt)
            self.assertNotIn(HOODIE_DEV_PHRASE, user_prompt)

    def test_03_hyperfocus_and_kaiho_exclude_appearance_cosmetics_and_lore_rag(self):
        from core.nlp.generative.llm_provider import LLMProvider

        llm = LLMProvider.__new__(LLMProvider)
        llm.active_model = "uchuu"
        llm.base_system_prompt = "BASE_UNUSED"
        llm._init_system_prompt = MagicMock()
        llm.memory = MagicMock()
        llm.memory.get_memory_summary.return_value = ""
        llm.lore_rag = MagicMock()
        llm.lore_rag.search.return_value = "LORE_CHUNK_MUST_NOT_APPEAR"

        for source, slot in (("ide_bridge", "kasumi"), ("studio", "uchuu"), ("studio", "kaiho")):
            static_p = llm._get_static_system_prompt(source=source, slot=slot)
            dyn_p = llm._get_dynamic_context_prompt(user_text="какая у тебя косметика", source=source, slot=slot)
            combined = f"{static_p}\n{dyn_p}"
            self.assertNotIn("Внешность, стиль и любимая косметика", combined)
            self.assertNotIn("Embryolisse", combined)
            self.assertNotIn("Bioderma", combined)
            self.assertNotIn("пепельно-бежевые", combined)
            self.assertNotIn("LORE_CHUNK_MUST_NOT_APPEAR", combined)

        llm.lore_rag.search.assert_not_called()

    def test_04_studio_self_portrait_visual_anchor_and_outfit_rules(self):
        from core.nlp.generative.media_provider import (
            AKIRA_OUTFIT_EVENING,
            AKIRA_OUTFIT_HOODIE,
            AKIRA_OUTFIT_PAJAMAS,
            AKIRA_SELF_PORTRAIT_BASE_ANCHOR,
            MediaProvider,
            build_akira_self_portrait_prompt,
            is_akira_self_portrait_prompt,
        )

        for positive in (
            "нарисуй себя",
            "сделай свой арт",
            "твой портрет в стиле аниме",
            "нарисуй как ты выглядишь",
            "автопортрет в кофейне",
            "арт с тобой на фоне неона",
        ):
            self.assertTrue(is_akira_self_portrait_prompt(positive), positive)

        for negative in (
            "нарисуй чёрного кота",
            "нарисуй город будущего",
            "сделай арт с киберпанк машиной",
            "портрет старого капитана",
        ):
            self.assertFalse(is_akira_self_portrait_prompt(negative), negative)
            self.assertEqual(build_akira_self_portrait_prompt(negative), negative)

        default_out = build_akira_self_portrait_prompt("нарисуй себя")
        self.assertIn(AKIRA_SELF_PORTRAIT_BASE_ANCHOR, default_out)
        self.assertIn(AKIRA_OUTFIT_HOODIE, default_out)

        pajama_out = build_akira_self_portrait_prompt("нарисуй себя перед сном дома")
        self.assertIn(AKIRA_SELF_PORTRAIT_BASE_ANCHOR, pajama_out)
        self.assertIn(AKIRA_OUTFIT_PAJAMAS, pajama_out)

        evening_out = build_akira_self_portrait_prompt("сделай свой арт на вечеринке в ресторане")
        self.assertIn(AKIRA_SELF_PORTRAIT_BASE_ANCHOR, evening_out)
        self.assertIn(AKIRA_OUTFIT_EVENING, evening_out)

        custom_outfit_out = build_akira_self_portrait_prompt("нарисуй себя в красном свитере")
        self.assertIn(AKIRA_SELF_PORTRAIT_BASE_ANCHOR, custom_outfit_out)
        self.assertNotIn(AKIRA_OUTFIT_HOODIE, custom_outfit_out)
        self.assertNotIn(AKIRA_OUTFIT_PAJAMAS, custom_outfit_out)
        self.assertNotIn(AKIRA_OUTFIT_EVENING, custom_outfit_out)

        with tempfile.TemporaryDirectory(prefix="akira_img_ref_") as tmp:
            ref_img = Path(tmp) / "ref.png"
            ref_img.write_bytes(b"\x89PNG\r\n\x1a\n")
            mp = MediaProvider()
            captured_payloads = []

            fake_resp = MagicMock()
            fake_resp.status_code = 200
            fake_resp.json.return_value = {"data": [{"b64_json": "iVBORw0KGgo="}]}

            def _fake_post(url, headers=None, json=None, timeout=None):
                captured_payloads.append(json)
                return fake_resp

            with patch.object(mp, "_get_api_key", return_value="test-key"), \
                    patch.object(mp, "_check_media_budget"), \
                    patch.object(mp, "_record_media_usage"), \
                    patch.object(mp, "_get_storage_dirs", return_value=(tmp, tmp)), \
                    patch("core.nlp.generative.media_provider.requests.post", side_effect=_fake_post):
                out_path = mp.generate_image("нарисуй себя", ref_image_path=str(ref_img))
                self.assertTrue(os.path.exists(out_path))
                self.assertEqual(len(captured_payloads), 1)
                content = captured_payloads[0]["messages"][0]["content"]
                self.assertEqual(content[0]["type"], "text")
                self.assertIn(AKIRA_SELF_PORTRAIT_BASE_ANCHOR, content[0]["text"])
                self.assertEqual(content[1]["type"], "image_url")

    def test_05_zero_comments_todos_and_b006_in_touched_files(self):
        checked_files = (
            Path("services/persona_provider.py"),
            Path("tests/test_persona_appearance_canon.py"),
        )
        for path in checked_files:
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for default in list(node.args.defaults) + [
                        d for d in node.args.kw_defaults if d is not None
                    ]:
                        self.assertNotIsInstance(default, (ast.List, ast.Dict, ast.Set), f"{path}:{node.lineno}")
            forbidden_marker = "TO" + "DO"
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                self.assertNotEqual(tok.type, tokenize.COMMENT, f"Comment in {path}:{tok.start[0]}")
                if tok.type == tokenize.STRING:
                    self.assertNotIn(forbidden_marker, tok.string, f"Marker in {path}:{tok.start[0]}")

        mp_src = Path("core/nlp/generative/media_provider.py").read_text(encoding="utf-8")
        ast.parse(mp_src, filename="core/nlp/generative/media_provider.py")


if __name__ == "__main__":
    unittest.main()
