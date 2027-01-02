import os
import random
import re
import sqlite3
import threading
import time
from typing import Any

from core.logger import get_logger
from core.utils.config import load_config, resolve_user_data_file
from services.wikipedia.wikipedia_manager import WikipediaManager

logger = get_logger("music_trivia")

CACHE_TTL_SEC = 30 * 86400
DJ_COOLDOWN_SEC = 2400.0
DJ_TRIGGER_PROBABILITY = 0.18
MIN_TRACK_STABLE_SEC = 10.0
MIN_FACT_LEN = 45
MAX_FACT_LEN = 230

MUSIC_VALIDATOR_MARKERS = (
    "альбом",
    "сингл",
    "песня",
    "вокалист",
    "группа",
    "музыкант",
    "релиз",
    "трек",
    "саундтрек",
    "концерт",
)

PRIORITY_SECTION_KEYWORDS = (
    "история создания",
    "история",
    "интересные факты",
    "запись",
    "создание",
    "критика",
    "о песне",
    "о композиции",
    "описание",
    "музыкальное видео",
    "видеоклип",
    "клип",
    "сюжет",
    "успех",
    "признание",
    "значение",
    "наследие",
    "влияние",
)

SKIP_SECTION_KEYWORDS = (
    "примечания",
    "ссылки",
    "литература",
    "дискография",
    "состав",
    "участники",
    "см. также",
    "награды и номинации",
    "список композиций",
    "трек-лист",
    "чарты",
    "сертификац",
    "личная жизнь",
    "политик",
    "общественная позиция",
    "взгляды",
    "скандал",
    "судебн",
    "фильмография",
    "библиография",
    "видеография",
    "гастрол",
    "концертные туры",
    "инструменты",
    "оборудование",
    "хронология",
    "история релиз",
    "версии",
    "места в чартах",
    "позиции в чартах",
)

STORY_HOOK_KEYWORDS = (
    "изначально",
    "посвящена",
    "посвящён",
    "посвящен",
    "саундтрек",
    "вдохнов",
    "случайно",
    "назван",
    "рекорд",
    "запрещ",
    "грэмми",
    "написал",
    "написан",
    "записан",
    "впервые",
    "клип",
    "кавер",
    "сэмпл",
    "платинов",
    "дебютн",
    "легендарн",
    "культов",
)

MUSIC_ANCHOR_KEYWORDS = (
    "песн",
    "трек",
    "альбом",
    "сингл",
    "групп",
    "клип",
    "музык",
    "запис",
    "концерт",
    "вокал",
    "гитар",
    "сэмпл",
    "кавер",
    "релиз",
    "саундтрек",
    "хит",
    "грэмми",
    "сцен",
    "студи",
    "коллектив",
    "дуэт",
    "солист",
    "исполнител",
    "композиц",
    "мелоди",
    "текст",
    "припев",
    "куплет",
    "звучан",
    "аранжировк",
    "продюсер",
    "лейбл",
    "дебют",
    "шлем",
    "барабан",
    "синтезатор",
    "оркестр",
    "акустич",
    "ротац",
    "радио",
    "ремикс",
    "баллад",
)

DRY_ENCYCLOPEDIC_PATTERNS = (
    r"\b(?:родился|родилась|основана|образована|сформирована)\s+в\s+\d{4}\b",
    r"\b(?:российск|советск|американск|британск|шведск|немецк)\w+\s+(?:рок-|поп-|хип-хоп-|рэп-)?(?:группа|певец|певица|музыкант|исполнитель)\b",
    r"^[^—–]{1,70}\s+[—–]\s+(?:[а-яё\-]+\s+){0,3}(?:рок-|поп-|рэп-|хип-хоп-|метал-|инди-)?(?:группа|певец|певица|музыкант|исполнитель|коллектив|дуэт|песня|сингл|композиция|альбом)\b",
)

DANGLING_START_PATTERNS = (
    r"^(?:затем|потом|позже|позднее|вскоре|далее|спустя|впоследствии|в\s+дальнейшем)\b",
    r"^(?:после\s+(?:этого|чего|его|её|их|них|этой|этих))\b",
    r"^(?:в\s+(?:том\s+же|следующем|этом\s+же|тот\s+же|предыдущем)\s+(?:году|месяце|дне|альбоме|турне|сезоне))\b",
    r"^(?:через\s+(?:год|два|три|несколько|пару|месяц|неделю)|на\s+следующий\s+день)\b",
    r"^(?:в\s+то\s+же\s+время|тем\s+временем|к\s+тому\s+времени|к\s+этому\s+времени|на\s+тот\s+момент)\b",
    r"^(?:тогда\s+же|тогда|оттуда|там|здесь|туда|сюда)\b",
    r"^(?:однако|но|а|и|также|кроме\s+того|помимо\s+этого|при\s+этом|тем\s+не\s+менее|впрочем)\b",
    r"^(?:в\s+результате|в\s+итоге|поэтому|потому|вследствие\s+этого|благодаря\s+этому|из-за\s+этого|вместо\s+этого|несмотря\s+на\s+это)\b",
    r"^(?:напротив|между\s+тем|более\s+того|к\s+тому\s+же|вдобавок|наконец|вместе\s+с\s+тем|в\s+свою\s+очередь|таким\s+образом)\b",
    r"^(?:именно\s+(?:поэтому|тогда|там|так|это))\b",
    r"^(?:по\s+(?:его|её|их)\s+словам|по\s+словам|по\s+мнению|согласно|как\s+(?:отмечал|утверждал|вспоминал|признавал|заявил))\b",
    r"^(?:он|она|оно|они|его|её|их|ему|ей|им|ним|ней|ними)\b",
    r"^(?:этот|эта|это|эти|тот|та|то|те|такой|такая|такое|такие|оба|обе)\b",
    r"^(?:другой|другая|другие|остальные|следующий|следующая|предыдущий|предыдущая)\b",
)

BORING_CHART_PATTERNS = (
    r"\b(?:занял[аи]?|достиг\w*|поднял\w*|дебютировал\w*|расположил\w*|оказал\w*)\s+(?:на\s+)?(?:[2-9]\d|\d{3})(?:-[йеяюм]|-м)?\s*(?:мест|строчк|позиц)",
    r"\bпродержал\w*\s+в\s+чарт\w*\s+\d+\s+недел",
)

NON_BREAKING_ABBREVS = {
    "г", "гг", "в", "вв", "т", "им", "ул", "см", "ср", "др", "пр", "напр",
    "тыс", "млн", "млрд", "ст", "стр", "гл", "вып", "изд", "ред", "соч",
    "пер", "англ", "фр", "нем", "исп", "итал", "лат", "греч", "рус", "яз",
    "mr", "mrs", "ms", "dr", "st", "jr", "sr", "vs", "ft", "feat", "no",
}

SAFE_LOWERCASE_STARTERS = {
    "песня", "трек", "альбом", "группа", "клип", "видеоклип", "сингл",
    "композиция", "музыка", "текст", "название", "запись", "релиз",
    "изначально", "шлемы", "коллектив", "дуэт", "дебютный", "дебютная",
    "в", "на", "при", "во", "для", "по", "с", "у", "из", "к",
}


def _normalize_entity_part(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def _extract_primary_artist(artist_str: str) -> str:
    raw = str(artist_str or "").strip()
    if not raw:
        return ""
    parts = re.split(r",|\s+feat\.?\s+|\s+ft\.?\s+|\s*&\s*", raw, flags=re.IGNORECASE)
    return parts[0].strip() if parts else raw


def _extract_all_artists(artist_str: str) -> list[str]:
    raw = str(artist_str or "").strip()
    if not raw:
        return []
    parts = re.split(r",|\s+feat\.?\s+|\s+ft\.?\s+|\s*&\s*", raw, flags=re.IGNORECASE)
    return [p.strip() for p in parts if p.strip()]


def clean_wiki_for_tts(text: str) -> str:
    if not text:
        return ""
    cleaned = str(text).replace("\u0301", "")
    cleaned = re.sub(r"\[[^\]]*\]", "", cleaned)
    cleaned = re.sub(r"\([^)]*(?:англ\.|лат\.|род\.|произн\.|МФА|ˈ|ˌ|\[|/)[^)]*\)", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\([^)]{0,40}\)", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"\s+([.,!?;:])", r"\1", cleaned)
    return cleaned.strip()


def is_music_article(article_text: str) -> bool:
    if not article_text:
        return False
    low = article_text.lower()
    if "может означать:" in low[:350] or "многозначный термин" in low[:350]:
        return False
    intro_low = low[:900]
    intro_hits = sum(1 for marker in MUSIC_VALIDATOR_MARKERS if marker in intro_low)
    if intro_hits < 1:
        return False
    hits = sum(1 for marker in MUSIC_VALIDATOR_MARKERS if marker in low)
    if len(low) < 400:
        return hits >= 1
    return hits >= 2


def _article_mentions_entity(article_title: str, article_text: str, entity_name: str) -> bool:
    clean_ent = re.sub(r"\([^)]*\)", "", str(entity_name or "").strip().lower())
    tokens = [tok for tok in re.findall(r"[a-zа-яё0-9]+", clean_ent) if len(tok) >= 2]
    if not tokens:
        return True
    haystack = (str(article_title or "") + " " + str(article_text or "")[:3000]).lower()
    if clean_ent in haystack:
        return True
    if len(tokens) == 1:
        return bool(re.search(rf"\b{re.escape(tokens[0])}\b", haystack))
    matched = sum(1 for tok in tokens if tok in haystack)
    return matched >= max(1, int(len(tokens) * 0.6))


def _split_sections(raw_extract: str) -> list[tuple[str, str]]:
    sections: list[tuple[str, str]] = []
    cur_title = "intro"
    cur_lines: list[str] = []
    for line in str(raw_extract or "").splitlines():
        m = re.match(r"^\s*={2,4}\s*([^=]+?)\s*={2,4}\s*$", line)
        if m:
            body = "\n".join(cur_lines).strip()
            if body:
                sections.append((cur_title, body))
            cur_title = m.group(1).strip().lower()
            cur_lines = []
        else:
            cur_lines.append(line)
    body = "\n".join(cur_lines).strip()
    if body:
        sections.append((cur_title, body))
    return sections


def _is_dry_bio_sentence(sentence: str) -> bool:
    low = sentence.lower()
    return any(re.search(pat, low) for pat in DRY_ENCYCLOPEDIC_PATTERNS)


def _score_sentence(
    sentence: str,
    section_priority: int,
    subject_hints: tuple[str, ...] = (),
) -> int:
    low = sentence.lower()
    score = section_priority * 10
    for hook in STORY_HOOK_KEYWORDS:
        if hook in low:
            score += 6
    for hint in subject_hints:
        clean_h = str(hint or "").strip().lower()
        if len(clean_h) >= 3 and clean_h in low:
            score += 8
    if _is_dry_bio_sentence(sentence):
        score -= 12
    if 70 <= len(sentence) <= 190:
        score += 3
    return score


def _is_non_breaking_dot(text: str, dot_idx: int) -> bool:
    if dot_idx <= 0 or text[dot_idx] != ".":
        return False
    start = dot_idx - 1
    while start >= 0 and text[start].isalpha():
        start -= 1
    word = text[start + 1:dot_idx]
    if not word:
        return False
    if len(word) == 1 and word.isupper():
        return True
    if word.lower() in NON_BREAKING_ABBREVS:
        return True
    return False


def _split_sentences_safe(text: str) -> list[str]:
    sentences: list[str] = []
    buf: list[str] = []
    in_guillemets = 0
    in_double_quotes = False
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        buf.append(ch)
        if ch == "«":
            in_guillemets += 1
        elif ch == "»":
            in_guillemets = max(0, in_guillemets - 1)
        elif ch == '"':
            in_double_quotes = not in_double_quotes

        if ch in ".!?" and in_guillemets == 0 and not in_double_quotes:
            if ch == "." and _is_non_breaking_dot(text, i):
                i += 1
                continue
            j = i + 1
            while j < n and text[j] in "»\"')]}":
                buf.append(text[j])
                j += 1
            if j >= n or text[j].isspace():
                k = j
                while k < n and text[k].isspace():
                    k += 1
                next_ch = text[k] if k < n else ""
                if not next_ch or next_ch.isupper() or next_ch in "«\"0123456789":
                    seg = "".join(buf).strip()
                    if seg:
                        sentences.append(seg)
                    buf = []
                    i = k
                    continue
            i = j
            continue
        i += 1
    rem = "".join(buf).strip()
    if rem:
        sentences.append(rem)
    return sentences


BANNED_TITLE_MARKERS = (
    "список ",
    "саундтрек",
    "радиостанц",
    "grand theft auto",
    "дискография",
    "фильмография",
    "видеография",
)

JUNK_FACT_MARKERS = (
    "трек-лист",
    "жанр:",
    "dj:",
    "лейбл:",
    "продюсер:",
    "формат:",
    "длительность:",
    "список композиций",
    "см. также",
    "хронология",
)

BAD_TRAILING_PATTERNS = (
    r"\b(?:ft|feat|vs|etc|см|напр|др|т\.\s*д|т\.\s*п)\.$",
    r"[,:;\-—–]$",
)


def _is_relevant_article_title(article_title: str, expected_name: str) -> bool:
    title_raw = str(article_title or "").strip().lower()
    expected_raw = str(expected_name or "").strip().lower()
    if not title_raw or not expected_raw:
        return False
    if any(marker in title_raw for marker in BANNED_TITLE_MARKERS):
        return False

    title_base = re.sub(r"\([^)]*\)", "", title_raw).strip()
    title_base = re.sub(r"\s+", " ", title_base)
    expected_clean = re.sub(r"\([^)]*\)", "", expected_raw).strip()
    expected_clean = re.sub(r"\s+", " ", expected_clean)
    if not title_base or not expected_clean:
        return False

    if expected_clean == title_base:
        return True

    exp_tokens = [tok for tok in re.findall(r"[a-zа-яё0-9]+", expected_clean) if len(tok) >= 2]
    title_tokens = set(re.findall(r"[a-zа-яё0-9]+", title_base))
    if not exp_tokens or not title_tokens:
        return False

    if len(exp_tokens) == 1:
        return exp_tokens[0] in title_tokens

    matched = sum(1 for tok in exp_tokens if tok in title_tokens)
    return matched >= max(1, int(len(exp_tokens) * 0.6))


def _has_music_or_subject_anchor(low_sent: str, subject_hints: tuple[str, ...] = ()) -> bool:
    if any(anchor in low_sent for anchor in MUSIC_ANCHOR_KEYWORDS):
        return True
    for hint in subject_hints:
        clean_h = str(hint or "").strip().lower()
        if len(clean_h) >= 3 and clean_h in low_sent:
            return True
    return False


def _is_valid_standalone_fact(sent: str, subject_hints: tuple[str, ...] = ()) -> bool:
    if not sent:
        return False
    if sent[0] in "»\"')]},.;:-—–*•":
        return False
    if sent[0].isalpha() and sent[0].islower():
        return False
    if sent.count("«") != sent.count("»") or (sent.count('"') % 2) != 0:
        return False
    if sent.count("(") != sent.count(")") or sent.count(":") >= 2:
        return False
    if re.search(r"[а-яё][А-ЯЁ]", sent):
        return False
    low = sent.lower()
    if any(re.search(pat, low) for pat in DANGLING_START_PATTERNS):
        return False
    if any(re.search(pat, low) for pat in BORING_CHART_PATTERNS):
        return False
    if any(marker in low for marker in JUNK_FACT_MARKERS):
        return False
    if any(re.search(pat, low) for pat in BAD_TRAILING_PATTERNS):
        return False
    if re.search(r"\b(?:я\s+не|я\s+писал|я\s+написал|я\s+хотел|моей\s+подружк|мне\s+казалось)\b", low):
        return False
    ru_words = re.findall(r"[а-яё]{2,}", low)
    if len(ru_words) < 4:
        return False
    if not _has_music_or_subject_anchor(low, subject_hints=subject_hints):
        return False
    return True


def _clean_section_paragraphs(sec_body: str) -> list[str]:
    paragraphs: list[str] = []
    for raw_line in str(sec_body or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line[0] in "*•-–—|!" or re.match(r"^\d+[\.\)]\s+", line):
            continue
        colon_pos = line.find(":")
        if 0 < colon_pos <= 24:
            continue
        cleaned = clean_wiki_for_tts(line)
        if cleaned:
            paragraphs.append(cleaned)
    return paragraphs


def extract_story_facts(
    article_text: str,
    max_facts: int = 12,
    subject_hints: tuple[str, ...] = (),
) -> list[str]:
    if not article_text or not is_music_article(article_text):
        return []

    sections = _split_sections(article_text)
    candidates: list[tuple[int, str]] = []
    seen_norm: set[str] = set()

    for sec_title, sec_body in sections:
        if any(skip in sec_title for skip in SKIP_SECTION_KEYWORDS):
            continue
        is_priority = any(k in sec_title for k in PRIORITY_SECTION_KEYWORDS)
        sec_prio = 2 if is_priority else (0 if sec_title == "intro" else 1)

        paragraphs = _clean_section_paragraphs(sec_body)
        if not paragraphs:
            continue

        raw_sentences: list[str] = []
        for para in paragraphs:
            raw_sentences.extend(_split_sentences_safe(para))

        if sec_title == "intro" and raw_sentences and _is_dry_bio_sentence(raw_sentences[0]):
            raw_sentences = raw_sentences[1:]

        idx = 0
        while idx < len(raw_sentences):
            sent = raw_sentences[idx]
            if len(sent) < MIN_FACT_LEN and idx + 1 < len(raw_sentences):
                merged = f"{sent} {raw_sentences[idx + 1]}"
                if MIN_FACT_LEN <= len(merged) <= MAX_FACT_LEN:
                    sent = merged
                    idx += 1
            idx += 1

            if len(sent) < MIN_FACT_LEN or len(sent) > MAX_FACT_LEN:
                continue
            if not re.search(r"[а-яА-ЯёЁ]", sent):
                continue
            if not _is_valid_standalone_fact(sent, subject_hints=subject_hints):
                continue
            norm = sent.lower()
            if norm in seen_norm:
                continue
            seen_norm.add(norm)
            candidates.append((_score_sentence(sent, sec_prio, subject_hints=subject_hints), sent))

    candidates.sort(key=lambda item: item[0], reverse=True)
    return [text for _, text in candidates[:max_facts]]


def extract_yandex_editorial_facts(
    raw_text: str,
    subject_hints: list[str] | None = None,
    max_facts: int = 6,
) -> list[str]:
    cleaned = re.sub(r"https?:[/]{2}\S+", " ", str(raw_text or ""))
    cleaned = clean_wiki_for_tts(cleaned)
    if not cleaned:
        return []

    hints = tuple(str(h).strip().lower() for h in (subject_hints or []) if str(h).strip())
    facts: list[str] = []
    seen: set[str] = set()
    for sent in _split_sentences_safe(cleaned):
        if len(sent) < 40 or len(sent) > 280:
            continue
        if not _is_valid_standalone_fact(sent, subject_hints=hints):
            continue
        norm = sent.lower()
        if norm in seen:
            continue
        seen.add(norm)
        facts.append(sent)
        if len(facts) >= max_facts:
            break
    return facts


def build_spotify_metadata_facts(track_info: dict[str, Any]) -> list[str]:
    facts: list[str] = []
    title = str(track_info.get("title") or "").strip()
    artist = str(track_info.get("artist") or "").strip()
    album = str(track_info.get("album") or "").strip()
    year = str(track_info.get("release_year") or "").strip()
    artists_list = _extract_all_artists(artist)

    if album and year:
        facts.append(f"трек «{title}» вышел в {year} году на альбоме «{album}»")
    elif album:
        facts.append(f"эта композиция входит в альбом «{album}»")
    elif year:
        facts.append(f"трек «{title}» увидел свет в {year} году")

    if len(artists_list) >= 2:
        co_artists = ", ".join(artists_list[1:3])
        facts.append(f"это совместный фит {artists_list[0]} вместе с {co_artists}")

    return facts


def format_trivia_speech(
    fact_text: str,
    artist_name: str = "",
    track_name: str = "",
    source: str = "wikipedia",
    user_gender: str = "male",
    rng: random.Random | None = None,
) -> str:
    chooser = rng if rng is not None else random
    end_a = "а" if str(user_gender or "male").strip().lower() == "female" else ""
    artist = str(artist_name or "этот исполнитель").strip()
    fact_clean = str(fact_text or "").strip()
    if fact_clean and fact_clean[-1] in ".!?":
        fact_no_dot = fact_clean[:-1]
    else:
        fact_no_dot = fact_clean
    first_word_match = re.match(r"^[А-ЯЁа-яёA-Za-z]+", fact_clean)
    first_word = first_word_match.group(0).lower() if first_word_match else ""
    if first_word in SAFE_LOWERCASE_STARTERS and len(fact_clean) > 1:
        fact_clause_start = fact_clean[0].lower() + fact_clean[1:]
    else:
        fact_clause_start = fact_clean

    if source in ("spotify", "yandex_music", "metadata"):
        templates = [
            f"Кстати, {fact_no_dot} ✨",
            f"Люблю этот вайб! Между прочим, {fact_no_dot} 🎧",
            f"Из моих музыкальных заметок: {fact_no_dot}.",
        ]
        return chooser.choice(templates)

    templates = [
        f"О, раз уж играет {artist} — а ты знал{end_a}, что {fact_clause_start.rstrip('.!?')}?",
        f"Обожаю этот трек! Кстати, факт в тему: {fact_clean} ✨",
        f"Минутка музыкального кэша: {fact_clean}",
        f"Секретная музыкальная байка про {artist}: {fact_clean} 🎧",
    ]
    return chooser.choice(templates)


class MusicTriviaService:
    def __init__(
        self,
        db_path: str | None = None,
        wiki_manager: WikipediaManager | None = None,
        yandex_client=None,
    ):
        self.db_path = db_path or resolve_user_data_file("music_trivia.db", "sql", sqlite_sidecars=True)
        self.wiki = wiki_manager if wiki_manager is not None else WikipediaManager(lang="ru")
        self._yandex_client = yandex_client
        self._lock = threading.RLock()
        self._last_dj_ts = 0.0
        self._tracked_key = ""
        self._tracked_since = 0.0
        self._dj_evaluated_for_key = ""
        self._was_playing = False
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        return sqlite3.connect(self.db_path, timeout=5.0)

    def _init_db(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS music_trivia_cache ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "entity_key TEXT NOT NULL, "
                    "artist_name TEXT NOT NULL, "
                    "track_name TEXT NOT NULL, "
                    "fact_text TEXT NOT NULL, "
                    "source TEXT NOT NULL, "
                    "is_spoken INTEGER NOT NULL DEFAULT 0, "
                    "fetched_at REAL NOT NULL"
                    ")"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_music_trivia_entity ON music_trivia_cache(entity_key, is_spoken)"
                )

    def _get_cached_rows(self, entity_key: str) -> list[dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    "SELECT id, fact_text, source, is_spoken, fetched_at "
                    "FROM music_trivia_cache WHERE entity_key = ?",
                    (entity_key,),
                )
                valid_rows: list[dict[str, Any]] = []
                bad_ids: list[int] = []
                for row in cur.fetchall():
                    row_id = int(row[0])
                    fact_text = str(row[1] or "")
                    source = str(row[2] or "")
                    if source == "wikipedia" and not _is_valid_standalone_fact(fact_text):
                        bad_ids.append(row_id)
                        continue
                    valid_rows.append(
                        {
                            "id": row_id,
                            "fact_text": fact_text,
                            "source": source,
                            "is_spoken": int(row[3] or 0),
                            "fetched_at": float(row[4] or 0.0),
                        }
                    )
                if bad_ids:
                    placeholders = ",".join("?" for _ in bad_ids)
                    conn.execute(f"DELETE FROM music_trivia_cache WHERE id IN ({placeholders})", bad_ids)
                return valid_rows

    def _store_facts(
        self,
        entity_key: str,
        artist_name: str,
        track_name: str,
        facts: list[str],
        source: str,
        now_ts: float | None = None,
    ) -> None:
        ts = float(now_ts if now_ts is not None else time.time())
        with self._lock:
            with self._connect() as conn:
                existing = {
                    row[0].strip().lower()
                    for row in conn.execute(
                        "SELECT fact_text FROM music_trivia_cache WHERE entity_key = ?",
                        (entity_key,),
                    ).fetchall()
                }
                for fact in facts:
                    clean = str(fact or "").strip()
                    if not clean or clean.lower() in existing:
                        continue
                    existing.add(clean.lower())
                    conn.execute(
                        "INSERT INTO music_trivia_cache "
                        "(entity_key, artist_name, track_name, fact_text, source, is_spoken, fetched_at) "
                        "VALUES (?, ?, ?, ?, ?, 0, ?)",
                        (entity_key, artist_name, track_name, clean, source, ts),
                    )
                conn.execute(
                    "UPDATE music_trivia_cache SET fetched_at = ? WHERE entity_key = ?",
                    (ts, entity_key),
                )

    def _mark_spoken(self, row_id: int) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute("UPDATE music_trivia_cache SET is_spoken = 1 WHERE id = ?", (int(row_id),))

    def _fetch_wikipedia_facts_cascade(
        self,
        track_name: str,
        artist_name: str,
        album_name: str = "",
    ) -> tuple[str, list[str]]:
        primary_artist = _extract_primary_artist(artist_name)
        track = str(track_name or "").strip()
        album = str(album_name or "").strip()
        hints = tuple(h for h in (track, album, primary_artist) if h)

        track_queries: list[str] = []
        if track:
            track_queries.append(f"{track} (песня)")
            if primary_artist:
                track_queries.append(f"{track} ({primary_artist})")

        for q in track_queries:
            res = self.wiki.fetch_article_full(q, timeout=2.5)
            if not res:
                continue
            article_title, extract = res
            if not _is_relevant_article_title(article_title, track):
                continue
            if primary_artist and not _article_mentions_entity(article_title, extract, primary_artist):
                continue
            facts = extract_story_facts(extract, subject_hints=hints)
            if facts:
                return f"track:{_normalize_entity_part(primary_artist)}:{_normalize_entity_part(track)}", facts

        album_queries: list[str] = []
        if album and album.lower() != track.lower():
            album_queries.append(f"{album} (альбом)")
            if primary_artist:
                album_queries.append(f"{album} (альбом {primary_artist})")

        for q in album_queries:
            res = self.wiki.fetch_article_full(q, timeout=2.5)
            if not res:
                continue
            article_title, extract = res
            if not _is_relevant_article_title(article_title, album):
                continue
            if primary_artist and not _article_mentions_entity(article_title, extract, primary_artist):
                continue
            facts = extract_story_facts(extract, subject_hints=hints)
            if facts:
                return f"album:{_normalize_entity_part(primary_artist)}:{_normalize_entity_part(album)}", facts

        artist_queries: list[str] = []
        if primary_artist:
            artist_queries.extend([
                f"{primary_artist} (группа)",
                f"{primary_artist} (музыкант)",
                f"{primary_artist} (певец)",
                f"{primary_artist} (певица)",
                primary_artist,
            ])

        for q in artist_queries:
            res = self.wiki.fetch_article_full(q, timeout=2.5)
            if not res:
                continue
            article_title, extract = res
            if not _is_relevant_article_title(article_title, primary_artist):
                continue
            facts = extract_story_facts(extract, subject_hints=hints)
            if facts:
                return f"artist:{_normalize_entity_part(primary_artist)}", facts

        return "", []

    def _get_yandex_client(self):
        if self._yandex_client is not None:
            return self._yandex_client
        try:
            from core.system.actions import ym_manager
            if getattr(ym_manager, "client", None) is not None:
                return ym_manager.client
            if hasattr(ym_manager, "_init_client") and ym_manager._init_client():
                return getattr(ym_manager, "client", None)
        except Exception as exc:
            logger.debug("Yandex Music client unavailable for trivia: %s", exc)
        return None

    def _fetch_yandex_music_facts_cascade(
        self,
        title: str,
        artist: str,
        track_info: dict[str, Any] | None = None,
    ) -> tuple[str, list[str]]:
        client = self._get_yandex_client()
        if client is None:
            return "", []

        primary_artist = _extract_primary_artist(artist)
        hints = [h for h in (primary_artist, title) if h]
        track_obj = None
        artist_id = None

        try:
            raw_tid = (track_info or {}).get("track_id")
            if raw_tid and hasattr(client, "tracks"):
                found = client.tracks([str(raw_tid)])
                if found:
                    track_obj = found[0]
        except Exception as exc:
            logger.debug("Yandex track lookup by id skipped: %s", exc)

        if track_obj is None and title and hasattr(client, "search"):
            try:
                query = f"{primary_artist} {title}".strip() if primary_artist else title
                search_res = client.search(query, type_="track")
                tracks_block = getattr(search_res, "tracks", None)
                results = getattr(tracks_block, "results", None) or []
                norm_title = _normalize_entity_part(title)
                norm_artist = _normalize_entity_part(primary_artist)
                for cand in results[:5]:
                    c_title = _normalize_entity_part(str(getattr(cand, "title", "") or ""))
                    c_artists = getattr(cand, "artists", None) or []
                    c_artist_names = " ".join(
                        _normalize_entity_part(str(getattr(a, "name", "") or "")) for a in c_artists
                    )
                    if norm_title and norm_title in c_title:
                        if not norm_artist or norm_artist in c_artist_names or c_artist_names in norm_artist:
                            track_obj = cand
                            break
                if track_obj is None and results:
                    track_obj = results[0]
            except Exception as exc:
                logger.debug("Yandex track search for trivia skipped: %s", exc)

        if track_obj is not None:
            track_texts: list[str] = []
            short_desc = str(getattr(track_obj, "short_description", "") or "").strip()
            if short_desc:
                track_texts.append(short_desc)

            tid = getattr(track_obj, "id", None)
            if tid and hasattr(client, "track_supplement"):
                try:
                    supp = client.track_supplement(tid)
                    supp_desc = str(getattr(supp, "description", "") or "").strip()
                    if supp_desc:
                        track_texts.append(supp_desc)
                except Exception as exc:
                    logger.debug("Yandex track_supplement skipped: %s", exc)

            if track_texts:
                track_facts = extract_yandex_editorial_facts("\n".join(track_texts), subject_hints=hints)
                if track_facts:
                    return f"ym_track:{_normalize_entity_part(primary_artist)}:{_normalize_entity_part(title)}", track_facts

            c_artists = getattr(track_obj, "artists", None) or []
            if c_artists:
                artist_id = getattr(c_artists[0], "id", None)

        if artist_id is None and primary_artist and hasattr(client, "search"):
            try:
                search_art = client.search(primary_artist, type_="artist")
                artists_block = getattr(search_art, "artists", None)
                art_results = getattr(artists_block, "results", None) or []
                if art_results:
                    artist_id = getattr(art_results[0], "id", None)
            except Exception as exc:
                logger.debug("Yandex artist search for trivia skipped: %s", exc)

        if artist_id is not None and hasattr(client, "artists_about"):
            try:
                about = client.artists_about(artist_id)
                desc = str(getattr(about, "description", "") or "").strip()
                if desc:
                    artist_facts = extract_yandex_editorial_facts(desc, subject_hints=hints)
                    if artist_facts:
                        return f"ym_artist:{_normalize_entity_part(primary_artist)}", artist_facts
            except Exception as exc:
                logger.debug("Yandex artists_about skipped: %s", exc)

        return "", []

    def get_trivia_for_track(
        self,
        track_info: dict[str, Any],
        is_direct: bool = False,
        cfg: dict[str, Any] | None = None,
        now_ts: float | None = None,
    ) -> str | None:
        if not isinstance(track_info, dict):
            return None
        title = str(track_info.get("title") or "").strip()
        artist = str(track_info.get("artist") or "").strip()
        album = str(track_info.get("album") or "").strip()
        if not title and not artist:
            return None

        primary_artist = _extract_primary_artist(artist)
        now_val = float(now_ts if now_ts is not None else time.time())
        conf = cfg if isinstance(cfg, dict) else load_config()
        user_gender = str(conf.get("user_gender") or "male").strip().lower()

        ym_track_key = f"ym_track:{_normalize_entity_part(primary_artist)}:{_normalize_entity_part(title)}"
        ym_artist_key = f"ym_artist:{_normalize_entity_part(primary_artist)}" if primary_artist else ""
        track_key = f"track:{_normalize_entity_part(primary_artist)}:{_normalize_entity_part(title)}"
        album_key = f"album:{_normalize_entity_part(primary_artist)}:{_normalize_entity_part(album)}" if album else ""
        artist_key = f"artist:{_normalize_entity_part(primary_artist)}" if primary_artist else track_key

        all_cached: list[dict[str, Any]] = []
        latest_fetch = 0.0
        lookup_keys = [k for k in (ym_track_key, ym_artist_key, track_key, album_key, artist_key) if k]
        for key in dict.fromkeys(lookup_keys):
            rows = self._get_cached_rows(key)
            for row in rows:
                latest_fetch = max(latest_fetch, row["fetched_at"])
                all_cached.append(row)

        unspoken = [r for r in all_cached if r["is_spoken"] == 0]
        cache_fresh = bool(all_cached) and (now_val - latest_fetch) < CACHE_TTL_SEC

        if not unspoken and not cache_fresh:
            ym_entity_key, ym_facts = self._fetch_yandex_music_facts_cascade(title, artist, track_info=track_info)
            if ym_facts and ym_entity_key:
                self._store_facts(ym_entity_key, primary_artist or artist, title, ym_facts, "yandex_editorial", now_ts=now_val)
                all_cached = self._get_cached_rows(ym_entity_key)
                unspoken = [r for r in all_cached if r["is_spoken"] == 0]
            else:
                entity_key, wiki_facts = self._fetch_wikipedia_facts_cascade(title, artist, album_name=album)
                if wiki_facts and entity_key:
                    self._store_facts(entity_key, primary_artist or artist, title, wiki_facts, "wikipedia", now_ts=now_val)
                    all_cached = self._get_cached_rows(entity_key)
                    unspoken = [r for r in all_cached if r["is_spoken"] == 0]
                elif is_direct:
                    meta_facts = build_spotify_metadata_facts(track_info)
                    if meta_facts:
                        meta_source = "yandex_music" if track_info.get("source") == "yandex_music" else "spotify"
                        self._store_facts(track_key, primary_artist or artist, title, meta_facts, meta_source, now_ts=now_val)
                        all_cached = self._get_cached_rows(track_key)
                        unspoken = [r for r in all_cached if r["is_spoken"] == 0]

        if not is_direct:
            unspoken = [r for r in unspoken if r.get("source") in ("yandex_editorial", "wikipedia")]

        if unspoken:
            picked = random.choice(unspoken)
            self._mark_spoken(picked["id"])
            return format_trivia_speech(
                picked["fact_text"],
                artist_name=primary_artist or artist,
                track_name=title,
                source=picked["source"],
                user_gender=user_gender,
            )

        if not is_direct:
            return None

        meta_facts = build_spotify_metadata_facts(track_info)
        if meta_facts:
            meta_source = "yandex_music" if track_info.get("source") == "yandex_music" else "spotify"
            meta_line = format_trivia_speech(
                meta_facts[0],
                artist_name=primary_artist or artist,
                track_name=title,
                source=meta_source,
                user_gender=user_gender,
            )
            return f"Все главные байки про {primary_artist or artist} я тебе уже рассказывала! {meta_line}"

        who = primary_artist or artist or f"«{title}»"
        return f"Кажется, все самые интересные истории про {who} я тебе уже рассказала — не хочу повторяться 😉"

    def evaluate_dj_trigger(
        self,
        track_info: dict[str, Any] | None,
        now_mono: float | None = None,
        is_game_mode: bool = False,
        is_muted: bool = False,
        is_busy: bool = False,
        rand_val: float | None = None,
    ) -> bool:
        now_m = float(now_mono if now_mono is not None else time.monotonic())
        if not track_info or not track_info.get("is_playing") or not track_info.get("title"):
            self._tracked_key = ""
            self._tracked_since = 0.0
            self._was_playing = False
            return False

        is_session_start = not self._was_playing
        t_key = f"{_normalize_entity_part(track_info.get('artist', ''))}::{_normalize_entity_part(track_info.get('title', ''))}"
        if t_key != self._tracked_key:
            self._tracked_key = t_key
            self._tracked_since = now_m
            return False

        if self._dj_evaluated_for_key == t_key:
            return False

        if (now_m - self._tracked_since) < MIN_TRACK_STABLE_SEC:
            return False

        self._was_playing = True

        if is_game_mode or is_muted or is_busy:
            return False

        if self._last_dj_ts > 0.0 and (now_m - self._last_dj_ts) < DJ_COOLDOWN_SEC:
            self._dj_evaluated_for_key = t_key
            return False

        self._dj_evaluated_for_key = t_key
        threshold = DJ_TRIGGER_PROBABILITY if rand_val is not None else (0.45 if is_session_start else DJ_TRIGGER_PROBABILITY)
        roll = float(rand_val if rand_val is not None else random.random())
        if roll < threshold:
            self._last_dj_ts = now_m
            return True
        return False


_trivia_instance: MusicTriviaService | None = None


def get_music_trivia_service() -> MusicTriviaService:
    global _trivia_instance
    if _trivia_instance is None:
        _trivia_instance = MusicTriviaService()
    return _trivia_instance


def get_active_music_track_info(prefer_service: str = "") -> dict[str, Any] | None:
    from core.system.actions import _is_spotify_active, spotify_manager, ym_manager

    pref = str(prefer_service or "").strip().lower()
    if pref == "yandex":
        order = ("yandex", "spotify")
    elif pref == "spotify":
        order = ("spotify", "yandex")
    elif _is_spotify_active():
        order = ("spotify", "yandex")
    else:
        order = ("yandex", "spotify")

    fallback_info: dict[str, Any] | None = None
    for src in order:
        info = None
        try:
            if src == "yandex":
                info = ym_manager.get_currently_playing()
            else:
                info = spotify_manager.get_currently_playing()
        except Exception as exc:
            logger.debug("Active track probe failed for %s: %s", src, exc)
        if isinstance(info, dict) and info.get("title"):
            if info.get("is_playing"):
                return info
            if fallback_info is None:
                fallback_info = info

    try:
        from services.browser_media_detector import get_browser_now_playing
        browser_info = get_browser_now_playing()
        if isinstance(browser_info, dict) and browser_info.get("title"):
            if browser_info.get("is_playing"):
                return browser_info
            if fallback_info is None:
                fallback_info = browser_info
    except Exception as exc:
        logger.debug("Browser media probe skipped: %s", exc)

    return fallback_info


def poll_music_dj_for_main_window(main_window) -> None:
    if getattr(main_window, "_is_shutting_down", False) or getattr(main_window, "_music_dj_inflight", False):
        return
    if not getattr(main_window, "ui_revealed", False):
        return
    is_game = bool(getattr(main_window, "is_game_mode", False))
    is_muted = bool(getattr(main_window, "is_muted", False))
    is_busy = bool(main_window._is_user_actively_chatting())
    if is_game or is_muted or is_busy:
        return
    main_window._music_dj_inflight = True

    def _bg():
        try:
            info = get_active_music_track_info()
            svc = get_music_trivia_service()
            if svc.evaluate_dj_trigger(info, is_game_mode=is_game, is_muted=is_muted, is_busy=is_busy):
                reply = svc.get_trivia_for_track(info, is_direct=False, cfg=load_config())
                if reply:
                    main_window._music_trivia_ready.emit(reply)
        except Exception as exc:
            logger.debug("Music DJ background poll skipped: %s", exc)
        finally:
            main_window._music_dj_inflight = False

    threading.Thread(target=_bg, daemon=True).start()
