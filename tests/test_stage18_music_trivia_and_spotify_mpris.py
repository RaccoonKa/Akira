import io
import random
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


class TestStage18MusicTriviaAndSpotifyMpris(unittest.TestCase):
    def test_01_no_hash_comments_in_music_trivia(self):
        target = ROOT_DIR / "services" / "music_trivia.py"
        src = target.read_text(encoding="utf-8")
        comments = [
            tok.string
            for tok in tokenize.generate_tokens(io.StringIO(src).readline)
            if tok.type == tokenize.COMMENT
        ]
        self.assertEqual(comments, [])

    def test_02_anti_homonyms_and_music_validator(self):
        from services.music_trivia import MusicTriviaService, is_music_article

        non_music = "Кино — вид искусства, основанный на движущихся изображениях на экране в кинотеатрах."
        self.assertFalse(is_music_article(non_music))

        music_article = (
            "«Кино» — советская рок-группа из Ленинграда, основанная в 1982 году.\n"
            "== История создания ==\n"
            "Изначально группа называлась «Гарин и Гиперболоиды», а дебютный альбом «45» записан вместе с Борисом Гребенщиковым[1]."
        )
        self.assertTrue(is_music_article(music_article))

        fake_wiki = MagicMock()

        def _fake_fetch(q, timeout=2.5):
            if q == "Кино (группа)":
                return ("Кино (группа)", music_article)
            if q == "Кино":
                return ("Кино", non_music)
            return None

        fake_wiki.fetch_article_full.side_effect = _fake_fetch
        with tempfile.TemporaryDirectory(prefix="akira_trivia_hom_") as tmp:
            svc = MusicTriviaService(db_path=str(Path(tmp) / "trivia.db"), wiki_manager=fake_wiki)
            entity_key, facts = svc._fetch_wikipedia_facts_cascade("Группа крови", "Кино")
            self.assertEqual(entity_key, "artist:кино")
            self.assertTrue(any("Гарин и Гиперболоиды" in f for f in facts))

    def test_03_story_extractor_prefers_facts_over_dry_dates_and_cleans_tts(self):
        from services.music_trivia import extract_story_facts

        article = (
            "Linkin Park (англ. [ˈlɪŋkɪn pɑːrk]) — американская рок-группа, основанная в 1996 году в Калифорнии.\n"
            "== История создания ==\n"
            "Изначально коллектив назывался Xero, а их дебютный альбом Hybrid Theory побил рекорд продаж десятилетия[1][2]. "
            "Песня содержит сэмпл композиции «Gimme! Gimme! Gimme!» шведского квартета ABBA, за право использовать который было выплачено порядка 800 тысяч долларов. "
            "Она не основана на реальности, и я не писал её моей подружке из Гамбурга, как некоторые думают."
        )
        facts = extract_story_facts(article)
        self.assertTrue(facts)
        self.assertIn("Xero", facts[0])
        self.assertNotIn("[1]", facts[0])
        self.assertNotIn("основанная в 1996", facts[0])
        self.assertTrue(any("«Gimme! Gimme! Gimme!»" in f for f in facts))
        self.assertFalse(any(f.startswith("Gimme!") or f.startswith("gimme!") for f in facts))
        self.assertFalse(any("я не писал" in f.lower() for f in facts))

    def test_04_sqlite_cache_anti_repeat_and_spotify_metadata_fallback(self):
        from services.music_trivia import MusicTriviaService, format_trivia_speech

        male_line = format_trivia_speech(
            "Песня изначально была написана за десять минут.",
            artist_name="Кино",
            user_gender="male",
            rng=random.Random(1),
        )
        female_line = format_trivia_speech(
            "Песня изначально была написана за десять минут.",
            artist_name="Кино",
            user_gender="female",
            rng=random.Random(1),
        )
        if "знал" in male_line:
            self.assertIn("знал,", male_line)
            self.assertIn("знала,", female_line)

        fake_wiki = MagicMock()
        fake_wiki.fetch_article_full.return_value = (
            "Daft Punk",
            "Daft Punk — дуэт, альбом Discovery.\n"
            "== Интересные факты ==\n"
            "Шлемы роботов изначально появились случайно после взрыва сэмплера в студии звукозаписи.",
        )

        with tempfile.TemporaryDirectory(prefix="akira_trivia_db_") as tmp:
            svc = MusicTriviaService(db_path=str(Path(tmp) / "trivia.db"), wiki_manager=fake_wiki)
            track = {
                "title": "One More Time",
                "artist": "Daft Punk",
                "album": "Discovery",
                "release_year": "2001",
                "is_playing": True,
            }
            first = svc.get_trivia_for_track(track, is_direct=False, cfg={"user_gender": "male"}, now_ts=1000.0)
            self.assertIsNotNone(first)
            self.assertIn("шлемы роботов", first.lower())

            second_bg = svc.get_trivia_for_track(track, is_direct=False, cfg={"user_gender": "male"}, now_ts=1010.0)
            self.assertIsNone(second_bg)

            second_direct = svc.get_trivia_for_track(track, is_direct=True, cfg={"user_gender": "male"}, now_ts=1020.0)
            self.assertIsNotNone(second_direct)
            self.assertIn("Discovery", second_direct)

            fake_wiki_empty = MagicMock()
            fake_wiki_empty.fetch_article_full.return_value = None
            svc2 = MusicTriviaService(db_path=str(Path(tmp) / "trivia2.db"), wiki_manager=fake_wiki_empty)
            rare_track = {
                "title": "The Way I Are",
                "artist": "Timbaland, Keri Hilson",
                "album": "Shock Value",
                "release_year": "2007",
                "is_playing": True,
            }
            meta_reply = svc2.get_trivia_for_track(rare_track, is_direct=True, cfg={"user_gender": "female"}, now_ts=2000.0)
            self.assertIsNotNone(meta_reply)
            self.assertTrue("Shock Value" in meta_reply or "Keri Hilson" in meta_reply)

    def test_05_dj_trigger_fast_skip_cooldown_game_mode_and_parser_routing(self):
        from core.nlp.parser.command_parser import CommandParser
        from services.music_trivia import MusicTriviaService

        with tempfile.TemporaryDirectory(prefix="akira_trivia_dj_") as tmp:
            svc = MusicTriviaService(db_path=str(Path(tmp) / "dj.db"), wiki_manager=MagicMock())
            tr1 = {"title": "Track A", "artist": "Artist A", "is_playing": True}
            tr2 = {"title": "Track B", "artist": "Artist B", "is_playing": True}

            self.assertFalse(svc.evaluate_dj_trigger(tr1, now_mono=100.0, rand_val=0.05))
            self.assertFalse(svc.evaluate_dj_trigger(tr1, now_mono=105.0, rand_val=0.05))
            self.assertFalse(svc.evaluate_dj_trigger(tr1, now_mono=112.0, is_game_mode=True, rand_val=0.05))
            self.assertTrue(svc.evaluate_dj_trigger(tr1, now_mono=112.0, rand_val=0.05))
            self.assertFalse(svc.evaluate_dj_trigger(tr1, now_mono=130.0, rand_val=0.05))

            self.assertFalse(svc.evaluate_dj_trigger(tr2, now_mono=500.0, rand_val=0.05))
            self.assertFalse(svc.evaluate_dj_trigger(tr2, now_mono=515.0, rand_val=0.05))
            tr3 = {"title": "Track C", "artist": "Artist C", "is_playing": True}
            self.assertFalse(svc.evaluate_dj_trigger(tr3, now_mono=2600.0, rand_val=0.05))
            self.assertTrue(svc.evaluate_dj_trigger(tr3, now_mono=2615.0, rand_val=0.05))

        parser = CommandParser.__new__(CommandParser)
        self.assertEqual(parser._check_rules("расскажи про эту песню"), "spotify_music_trivia")
        self.assertEqual(parser._check_rules("расскажи факт о песне"), "spotify_music_trivia")
        self.assertEqual(parser._check_rules("история этой песни"), "spotify_music_trivia")
        self.assertEqual(parser._check_rules("откуда эта песня"), "spotify_music_trivia")
        self.assertEqual(parser._check_rules("интересный факт о треке"), "spotify_music_trivia")
        self.assertEqual(parser._check_rules("кто это поёт"), "spotify_music_trivia")
        self.assertEqual(parser._check_rules("кто такой Альберт Эйнштейн"), "search_wikipedia")

    def test_06_spotify_dbus_mpris_now_playing_like_and_local_seek(self):
        from services.spotify.spotify_manager import SpotifyManager

        dbus_sample = (
            '      dict entry(\n'
            '         string "PlaybackStatus"\n'
            '         variant             string "Playing"\n'
            '      )\n'
            '      dict entry(\n'
            '         string "Position"\n'
            '         variant             int64 32000000\n'
            '      )\n'
            '      dict entry(\n'
            '         string "Metadata"\n'
            '         variant             array [\n'
            '               dict entry(\n'
            '                  string "mpris:trackid"\n'
            '                  variant                      string "/com/spotify/track/2bLqfJjuC5syrsgDsZfGmn"\n'
            '               )\n'
            '               dict entry(\n'
            '                  string "mpris:length"\n'
            '                  variant                      uint64 215000000\n'
            '               )\n'
            '               dict entry(\n'
            '                  string "xesam:title"\n'
            '                  variant                      string "The Way I Are"\n'
            '               )\n'
            '               dict entry(\n'
            '                  string "xesam:album"\n'
            '                  variant                      string "Shock Value"\n'
            '               )\n'
            '               dict entry(\n'
            '                  string "xesam:artist"\n'
            '                  variant                      array [\n'
            '                        string "Timbaland"\n'
            '                        string "Keri Hilson"\n'
            '                     ]\n'
            '               )\n'
            '            ]\n'
            '      )\n'
        )
        parsed = SpotifyManager._parse_dbus_mpris_properties(dbus_sample)
        self.assertIsNotNone(parsed)
        self.assertTrue(parsed["is_playing"])
        self.assertEqual(parsed["title"], "The Way I Are")
        self.assertEqual(parsed["artist"], "Timbaland, Keri Hilson")
        self.assertEqual(parsed["track_id"], "2bLqfJjuC5syrsgDsZfGmn")
        self.assertEqual(parsed["progress_ms"], 32000)
        self.assertEqual(parsed["duration_ms"], 215000)

        mgr = SpotifyManager()
        sp = MagicMock()
        sp.current_user_playing_track.return_value = None
        sp.devices.return_value = {"devices": []}
        mgr.sp = sp
        with patch.object(mgr, "_load_client_id", return_value="a" * 32), \
                patch.object(mgr, "_init_client", return_value=True), \
                patch.object(mgr, "_local_now_playing", return_value=parsed):
            ok_like, msg_like = mgr.like_current()
            self.assertTrue(ok_like)
            self.assertIn("The Way I Are", msg_like)
            sp.current_user_saved_tracks_add.assert_called_with(["2bLqfJjuC5syrsgDsZfGmn"])

            with patch.object(mgr, "_local_seek", return_value=(True, 62000)):
                msg_seek = mgr.seek_position(delta_ms=30000)
                self.assertIn("1:02", msg_seek)

    def test_07_trivia_rejects_junk_tracklists_and_irrelevant_titles(self):
        from services.music_trivia import (
            _is_relevant_article_title,
            _is_valid_standalone_fact,
            extract_story_facts,
        )

        self.assertFalse(_is_relevant_article_title("Саундтрек Grand Theft Auto Online", "Erika"))
        self.assertFalse(_is_relevant_article_title("Список радиостанций", "Erika"))
        self.assertTrue(_is_relevant_article_title("Кино (группа)", "Кино"))
        self.assertTrue(_is_relevant_article_title("Hung Up (песня)", "Hung Up"))

        junk_line = "DJ: El Martillo и La Gata Жанр: латиноамериканская музыкаТрек-лист: Anuel AA ft."
        self.assertFalse(_is_valid_standalone_fact(junk_line))

        article = (
            "Исполнитель выпустил альбом и сингл.\n"
            "DJ: El Martillo и La Gata\n"
            "Жанр: латиноамериканская музыка\n"
            "Трек-лист: Anuel AA ft.\n"
            "== История создания ==\n"
            "Песня была записана случайно во время ночной репетиции и изначально задумывалась как акустическая баллада."
        )
        facts = extract_story_facts(article)
        self.assertEqual(len(facts), 1)
        self.assertIn("записана случайно", facts[0])

    def test_08_yandex_music_vlc_currently_playing_and_trivia_routing(self):
        from types import SimpleNamespace
        from core.system.actions import SystemActions
        from services.music_trivia import MusicTriviaService, get_active_music_track_info
        from services.yandex.yandex_music_manager import YandexMusicManager

        ym = YandexMusicManager.__new__(YandexMusicManager)
        ym.current_track = SimpleNamespace(
            id=424242,
            title="Группа крови",
            artists=[SimpleNamespace(name="Кино")],
            albums=[SimpleNamespace(title="Группа крови", year=1988)],
            duration_ms=285000,
        )
        ym.is_fading = False
        ym._standby_player = None
        ym.player = SimpleNamespace(
            is_playing=lambda: True,
            get_time=lambda: 32000,
            get_length=lambda: 285000,
        )

        info = ym.get_currently_playing()
        self.assertIsNotNone(info)
        self.assertTrue(info["is_playing"])
        self.assertEqual(info["title"], "Группа крови")
        self.assertEqual(info["artist"], "Кино")
        self.assertEqual(info["album"], "Группа крови")
        self.assertEqual(info["release_year"], "1988")
        self.assertEqual(info["device"], "VLC")
        self.assertEqual(info["source"], "yandex_music")
        self.assertEqual(info["progress_ms"], 32000)

        fake_spotify = SimpleNamespace(
            get_currently_playing=lambda: None,
            get_currently_playing_text=lambda: "Сейчас в Spotify ничего не играет.",
        )

        with patch("core.system.actions.ym_manager", ym), \
             patch("core.system.actions.spotify_manager", fake_spotify), \
             patch("core.system.actions._is_spotify_active", return_value=True):
            active = get_active_music_track_info()
            self.assertIsNotNone(active)
            self.assertEqual(active["source"], "yandex_music")
            self.assertEqual(active["title"], "Группа крови")

        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "trivia_ym.db")
            wiki_stub = SimpleNamespace(fetch_article_full=lambda q, timeout=2.5: None)
            svc = MusicTriviaService(db_path=db_path, wiki_manager=wiki_stub)
            with patch("core.system.actions.ym_manager", ym), \
                 patch("core.system.actions.spotify_manager", fake_spotify), \
                 patch("core.system.actions._is_spotify_active", return_value=False), \
                 patch("services.music_trivia.get_music_trivia_service", return_value=svc):
                reply = SystemActions.spotify_music_trivia("расскажи факт о песне")
                self.assertIn("1988", reply)
                self.assertIn("Группа крови", reply)

            self.assertFalse(svc.evaluate_dj_trigger(info, now_mono=10.0, rand_val=0.05))
            self.assertTrue(svc.evaluate_dj_trigger(info, now_mono=35.0, rand_val=0.05))

    def test_09_strict_dangling_opener_wrong_artist_album_and_abbrev_splitter(self):
        from services.music_trivia import (
            MusicTriviaService,
            _is_valid_standalone_fact,
            _split_sentences_safe,
            extract_story_facts,
            format_trivia_speech,
        )

        bad_openers = (
            "Затем группа отправилась в длительное турне по Европе и записала новый альбом.",
            "Позже он переехал в Москву и основал собственную студию звукозаписи.",
            "Однако сингл не попал в ротацию на радио из-за слишком долгого вступления.",
            "В том же году коллектив выпустил акустический сборник своих песен.",
            "Он также записал несколько гитарных партий для дебютного альбома.",
            "Композиция заняла 83-е место в еженедельном чарте синглов.",
            "Летом семья переехала в соседний район неподалёку от старого парка.",
        )
        for bad in bad_openers:
            self.assertFalse(_is_valid_standalone_fact(bad), f"Should reject: {bad}")

        good_fact = "Дебютный альбом группы был записан за три ночные смены в старой школьной студии."
        self.assertTrue(_is_valid_standalone_fact(good_fact))

        sents = _split_sentences_safe(
            "В. Цой написал текст этой песни в 1988 г. во время поездки на поезде. "
            "Затем песня вошла в альбом «Группа крови»."
        )
        self.assertEqual(len(sents), 2)
        self.assertTrue(sents[0].startswith("В. Цой"))

        article_with_noise = (
            "«Звезда» — популярная рок-группа и музыкальный коллектив.\n"
            "== Личная жизнь ==\n"
            "Солист группы любит готовить пасту и гулять с собакой по вечерам в парке.\n"
            "== История создания ==\n"
            "Затем группа переехала в другую студию и переписала весь припев заново. "
            "Песня «Север» изначально задумывалась как короткое инструментальное вступление к альбому."
        )
        extracted = extract_story_facts(article_with_noise, subject_hints=("Север", "Звезда"))
        self.assertEqual(len(extracted), 1)
        self.assertIn("Север", extracted[0])
        self.assertFalse(extracted[0].startswith("Затем"))

        wrong_song_article = (
            "«Солнце» — песня украинской певицы Ани Лорак, выпущенная как сингл с альбома.\n"
            "== История создания ==\n"
            "Песня «Солнце» была записана Ани Лорак в Греции и быстро стала радиохитом."
        )
        album_article = (
            "«Ночной свет» — второй студийный альбом группы «Орбита», вышедший в 2020 году.\n"
            "== Запись ==\n"
            "Альбом «Ночной свет» группы «Орбита» был записан на аналоговую плёнку без компьютерной обработки."
        )

        fake_wiki = MagicMock()

        def _fake_fetch(q, timeout=2.5):
            if q == "Солнце (песня)":
                return ("Солнце (песня)", wrong_song_article)
            if q == "Ночной свет (альбом)":
                return ("Ночной свет (альбом)", album_article)
            return None

        fake_wiki.fetch_article_full.side_effect = _fake_fetch
        with tempfile.TemporaryDirectory(prefix="akira_trivia_strict_") as tmp:
            svc = MusicTriviaService(db_path=str(Path(tmp) / "strict.db"), wiki_manager=fake_wiki)
            entity_key, facts = svc._fetch_wikipedia_facts_cascade("Солнце", "Орбита", album_name="Ночной свет")
            self.assertEqual(entity_key, "album:орбита:ночной свет")
            self.assertTrue(any("аналоговую плёнку" in f for f in facts))
            self.assertFalse(any("Ани Лорак" in f for f in facts))

            svc._store_facts(
                "artist:орбита",
                "Орбита",
                "Солнце",
                ["Затем группа уехала на гастроли и записала новый сингл в дороге."],
                "wikipedia",
                now_ts=1000.0,
            )
            self.assertEqual(svc._get_cached_rows("artist:орбита"), [])

        proper_speech = format_trivia_speech(
            "Виктор Цой написал эту песню за один вечер на кухне.",
            artist_name="Кино",
            user_gender="male",
            rng=random.Random(0),
        )
        self.assertNotIn("виктор Цой", proper_speech)


if __name__ == "__main__":
    unittest.main()
