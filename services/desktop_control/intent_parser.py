from dataclasses import dataclass, field
import re
from typing import Any


@dataclass
class DesktopIntent:
    action: str
    params: dict[str, Any] = field(default_factory=dict)
    raw_text: str = ""
    requires_main_thread: bool = False


_PROJECT_DISPATCH_AGENT_RE = re.compile(
    r"\b(?:антигравит\w*|antigravity|кодекс\w*|codex|task\.md)\b",
    re.IGNORECASE,
)
_PROJECT_DISPATCH_NOUN_RE = re.compile(
    r"\b(?:проект\w*|тз|техническ\w+\s+задани\w*|репозитори\w*|приложени\w*|бот\w*|сервис\w*|скрипт\w*|утилит\w*|сайт\w*)\b",
    re.IGNORECASE,
)
_PROJECT_DISPATCH_VERB_RE = re.compile(
    r"\b(?:созда\w*|сдела\w*|подготов\w*|переда\w*|отправ\w*|запуст\w*|накида\w*|сформиру\w*|разверн\w*)\b",
    re.IGNORECASE,
)

_THEORY_QUESTION_RE = re.compile(
    r"^\s*(?:что\s+такое|что\s+значит|сколько\s+стоит|сколько\s+стоят|как\s+работает|как\s+устроен\w*|"
    r"как\s+(?:склеить|объединить|конвертировать|перевести|распаковать|упаковать|сжать|создать|найти|сделать|проверить|удалить|увеличить|уменьшить|сбросить|вернуть)\b|"
    r"зачем\s+нуж\w+|расскажи\s+(?:про|о|об)|объясни|чем\s+отлича\w+|стоит\s+ли|почему\s+называ\w+|"
    r"какой\s+лучше\s+купить|what\s+is|how\s+does|how\s+to\b|how\s+much\s+does)\b",
    re.IGNORECASE,
)

_SMART_HOME_LIGHT_RE = re.compile(
    r"\b(?:свет\w*|ламп\w*|люстр\w*|подсветк\w*|диод\w*|ночник\w*|комнат\w*|лент\w*|гирлянд\w*)\b",
    re.IGNORECASE,
)

_NUMBER_RE = re.compile(r"\b(\d{1,5})\b")


def _normalize(text: str) -> str:
    cleaned = str(text or "").strip()
    cleaned = re.sub(r"^\s*(?:акира|аки|акирочка)[,!\s]+", "", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip()


def _is_project_dispatch_phrase(text: str) -> bool:
    if _PROJECT_DISPATCH_AGENT_RE.search(text) and _PROJECT_DISPATCH_VERB_RE.search(text) and _PROJECT_DISPATCH_NOUN_RE.search(text):
        return True
    if re.search(r"\b(?:создай|сделай|разверни)\s+(?:новый\s+)?проект\b", text, re.IGNORECASE):
        return True
    return False


def _extract_zoom_steps(low: str) -> int:
    m = re.search(r"\b(?:на\s+)?([1-9]\d?)\s*(?:шаг\w*|раз\w*|пункт\w*)?\b", low)
    if m:
        return max(1, min(5, int(m.group(1))))
    return 1


def _extract_path_or_alias(text: str) -> str:
    quoted = re.search(r"[\"«']([^\"»'\n]{1,260})[\"»']", text)
    if quoted:
        return quoted.group(1).strip()
    explicit = re.search(r"((?:~|[A-Za-z]:\\|/)[^\s\"'«»,;]+)", text)
    if explicit:
        return explicit.group(1).strip().rstrip(".!?,;:")
    low = text.lower()
    if re.search(r"\b(?:в\s+загрузках|загрузк\w*|downloads)\b", low):
        return "downloads"
    if re.search(r"\b(?:на\s+рабочем\s+столе|рабоч\w*\s+стол\w*|desktop)\b", low):
        return "desktop"
    if re.search(r"\b(?:в\s+документах|документ\w*|documents)\b", low):
        return "documents"
    if re.search(r"\b(?:в\s+картинках|в\s+изображениях|картинк\w*|изображени\w*|pictures)\b", low):
        return "pictures"
    if re.search(r"\b(?:в\s+проектах|проекты|projects)\b", low):
        return "projects"
    return ""


def _extract_named_file_or_folder(text: str, ext_regex: str = "") -> str:
    quoted = re.search(r"[\"«']([^\"»'\n]{1,260})[\"»']", text)
    if quoted:
        return quoted.group(1).strip()
    explicit = re.search(r"((?:~|[A-Za-z]:\\|/)[^\s\"'«»,;]+)", text)
    if explicit:
        return explicit.group(1).strip().rstrip(".!?,;:")
    if ext_regex:
        m_ext = re.search(r"([^\s\"'«»,;]+(?:" + ext_regex + r"))\b", text, re.IGNORECASE)
        if m_ext:
            return m_ext.group(1).strip().rstrip(".!?,;:")
    m_folder = re.search(
        r"\b(?:папк\w*|директори\w*|каталог\w*|архив\w*|файл\w*)\s+([^\s\"'«»,;!?]{2,120})",
        text,
        re.IGNORECASE,
    )
    if m_folder:
        cand = m_folder.group(1).strip().rstrip(".!?,;:")
        if cand.lower() not in (
            "в", "из", "на", "по", "для", "pdf", "пдф", "zip", "tar", "png", "jpg", "jpeg", "webp",
            "папка", "папки", "папку", "папке", "файл", "файла", "архив", "архива",
        ):
            return cand
    return _extract_path_or_alias(text)


def _extract_minutes(low: str) -> int | None:
    m_hr = re.search(r"(\d+)\s*(?:час\w*|ч\b|h\b|hour\w*)", low)
    if m_hr:
        return int(m_hr.group(1)) * 60
    if re.search(r"\b(?:на\s+)?час\b", low):
        return 60
    if re.search(r"\bполчаса\b", low):
        return 30
    m_min = re.search(r"(\d+)\s*(?:мин\w*|m\b|min\w*)", low)
    if m_min:
        return int(m_min.group(1))
    return None


def _extract_days(low: str) -> int | None:
    if re.search(r"\b(?:за\s+)?(?:последн\w+\s+)?недел\w*\b", low):
        return 7
    if re.search(r"\b(?:за\s+)?сегодн\w*\b", low):
        return 1
    if re.search(r"\b(?:за\s+)?(?:последн\w+\s+)?месяц\w*\b", low):
        return 30
    m = re.search(r"(?:за\s+(?:последн\w+\s+)?)?(\d+)\s*(?:дн\w*|день|суток|сутк\w*|days?)", low)
    if m:
        return int(m.group(1))
    return None


def _extract_min_size_mb(low: str) -> float | None:
    m_gb = re.search(r"(?:больше|крупнее|тяжелее|от|>)\s*(\d+(?:[.,]\d+)?)\s*(?:гб|gb)", low)
    if m_gb:
        return float(m_gb.group(1).replace(",", ".")) * 1024.0
    m_mb = re.search(r"(?:больше|крупнее|тяжелее|от|>)\s*(\d+(?:[.,]\d+)?)\s*(?:мб|mb)", low)
    if m_mb:
        return float(m_mb.group(1).replace(",", "."))
    return None


def _extract_extension(low: str) -> str:
    m = re.search(r"\b(?:\.|\b)(pdf|docx?|xlsx?|pptx?|txt|md|log|csv|json|zip|rar|7z|png|jpe?g|mp4|mkv|mp3|py|js|ts|exe|deb)\b", low)
    return m.group(1).lower() if m else ""


def _extract_file_path_token(text: str) -> str:
    quoted = re.search(r"[\"«']([^\"»'\n]{2,260})[\"»']", text)
    if quoted:
        return quoted.group(1).strip()
    path_match = re.search(r"((?:~|[A-Za-z]:\\|/)?[^\s,;]+?\.(?:log|txt|md|csv|json|toml|ya?ml|ini|env|pem|key|kdbx|vscdb))", text, re.IGNORECASE)
    if path_match:
        return path_match.group(1).strip().rstrip(".!?,;:")
    env_match = re.search(r"((?:~|[A-Za-z]:\\|/)?[^\s,;]*\.env(?:\.[A-Za-z0-9_-]+)?)", text, re.IGNORECASE)
    if env_match:
        return env_match.group(1).strip().rstrip(".!?,;:")
    return ""


def parse_desktop_intent(text: str) -> DesktopIntent | None:
    cleaned = _normalize(text)
    if len(cleaned) < 4 or len(cleaned) > 320:
        return None
    if _is_project_dispatch_phrase(cleaned):
        return None
    if _THEORY_QUESTION_RE.search(cleaned):
        return None

    low = cleaned.lower()

    if re.search(
        r"\b(?:(?:созда\w*|добав\w*|сдела\w*|открой)\s+(?:новый\s+)?(?:виртуальн\w+\s+)?рабоч\w*\s+стол\w*|"
        r"новый\s+(?:виртуальн\w+\s+)?рабоч\w*\s+стол\w*|"
        r"(?:create\s+(?:a\s+)?)?new\s+(?:virtual\s+)?(?:workspace|desktop))\b",
        low,
    ):
        return DesktopIntent(action="new_workspace", raw_text=cleaned)

    if re.search(r"\b(?:верн\w*|открой|восстанов\w*|reopen)\s+(?:закрыту\w*\s+|последню\w*\s+)?вкладк\w*\b", low):
        return DesktopIntent(action="active_hotkey", params={"hotkey": "reopen_tab", "steps": 1}, raw_text=cleaned)

    if (
        re.search(r"\b(?:на\s+весь\s+экран|во\s+весь\s+экран|полноэкранн\w+\s+режим\w*|выйди\s+из\s+полноэкранн\w+|toggle\s+fullscreen)\b", low)
        and not re.search(r"\b(?:видео|ролик\w*|фильм\w*|vlc)\b", low)
    ):
        return DesktopIntent(action="active_hotkey", params={"hotkey": "fullscreen", "steps": 1}, raw_text=cleaned)

    if re.search(r"\b(?:сброс\w*\s+масштаб\w*|обычн\w*\s+масштаб\w*|масштаб\w*\s+(?:100\s*%?|по\s+умолчанию|сброс\w*)|reset\s+zoom)\b", low):
        return DesktopIntent(action="active_hotkey", params={"hotkey": "zoom_reset", "steps": 1}, raw_text=cleaned)

    if not re.search(r"\b(?:громк\w*|звук\w*|ярк\w*|экран\w*|монитор\w*|видео)\b", low):
        if re.search(r"\b(?:увелич\w*\s+масштаб\w*|масштаб\w*\s+(?:побольше|больше|плюс|\+)|приблиз\w*|сделай\s+крупнее|zoom\s+in)\b", low):
            return DesktopIntent(
                action="active_hotkey",
                params={"hotkey": "zoom_in", "steps": _extract_zoom_steps(low)},
                raw_text=cleaned,
            )
        if re.search(r"\b(?:уменьш\w*\s+масштаб\w*|масштаб\w*\s+(?:поменьше|меньше|минус|-)|отдал\w*|сделай\s+мельче|zoom\s+out)\b", low):
            return DesktopIntent(
                action="active_hotkey",
                params={"hotkey": "zoom_out", "steps": _extract_zoom_steps(low)},
                raw_text=cleaned,
            )

    if re.search(r"\b(?:найд\w*|поищ\w*|провер\w*|покажи|ищи|find)\s+(?:точные\s+|одинаковые\s+)?дубликат\w*\b", low) or re.search(
        r"\bдубликат\w*\s+(?:файл\w*|в\s+загрузках|на\s+рабочем\s+столе|по\s+sha)\b", low
    ):
        dup_target = _extract_path_or_alias(cleaned)
        if re.search(r"\bзагрузк\w*\b", low) and re.search(r"\bрабоч\w*\s+стол\w*\b", low):
            dup_target = ""
        return DesktopIntent(action="find_duplicates", params={"target": dup_target}, raw_text=cleaned)

    if re.search(r"\b(?:склей|объедин\w*|собери|сделай|merge)\b", low) and re.search(r"\b(?:pdf|пдф)\b", low) and re.search(
        r"\b(?:картинк\w*|фото\w*|изображени\w*|скан\w*|страниц\w*|webp|png|jpe?g|images?|папк\w*)\b", low
    ):
        img_tokens = re.findall(r"([^\s\"'«»,;]+\.(?:webp|png|jpe?g))\b", cleaned, re.IGNORECASE)
        if len(img_tokens) >= 2:
            return DesktopIntent(action="merge_images_pdf", params={"sources": img_tokens}, raw_text=cleaned)
        src_pdf = _extract_named_file_or_folder(cleaned, ext_regex=r"\.(?:webp|png|jpe?g)")
        if src_pdf:
            return DesktopIntent(action="merge_images_pdf", params={"sources": src_pdf}, raw_text=cleaned)

    m_conv = re.search(r"\b(?:конверт\w*|перевед\w*|преобразу\w*|переконверт\w*|convert)\b", low)
    m_conv_fmt = re.search(r"(?:\bв\b|\bto\b|->|→)\s*\.?(webp|png|jpe?g)\b", low)
    if m_conv and m_conv_fmt:
        target_fmt = m_conv_fmt.group(1).lower()
        src_conv = _extract_named_file_or_folder(cleaned, ext_regex=r"\.(?:webp|png|jpe?g)")
        if src_conv:
            return DesktopIntent(
                action="convert_images",
                params={"source": src_conv, "target_format": target_fmt},
                raw_text=cleaned,
            )

    if re.search(r"\b(?:распаку\w*|разархивиру\w*|извлек\w*|unpack|extract|unzip|untar)\b", low):
        arc_src = _extract_named_file_or_folder(cleaned, ext_regex=r"\.(?:tar\.gz|tar\.bz2|tar\.xz|tgz|tar|zip)")
        if arc_src:
            return DesktopIntent(action="unpack_archive", params={"source": arc_src}, raw_text=cleaned)

    if re.search(r"\b(?:упаку\w*|заархивиру\w*|архивиру\w*|запаку\w*|сожм\w*|pack|archive)\b", low) and not re.search(
        r"\b(?:распаку\w*|дубликат\w*)\b", low
    ):
        arc_fmt = "zip"
        if re.search(r"\b(?:tar\.gz|tgz|тар\.?гз)\b", low):
            arc_fmt = "tar.gz"
        elif re.search(r"\btar\.bz2\b", low):
            arc_fmt = "tar.bz2"
        elif re.search(r"\btar\.xz\b", low):
            arc_fmt = "tar.xz"
        elif re.search(r"\btar\b", low):
            arc_fmt = "tar"
        pack_src = _extract_named_file_or_folder(cleaned)
        if pack_src:
            return DesktopIntent(
                action="pack_archive",
                params={"source": pack_src, "archive_format": arc_fmt},
                raw_text=cleaned,
            )

    if re.search(r"\b(?:отформатируй|форматируй|красивый|причеши|format|pretty)\s+json\b", low) and any(
        w in low for w in ("буфер", "clipboard", "буфере")
    ):
        return DesktopIntent(action="clipboard_format_json", raw_text=cleaned, requires_main_thread=True)

    if re.search(r"\b(?:истори\w*\s+буфер\w*|покажи\s+буфер|что\s+в\s+(?:истории\s+)?буфер\w*|clipboard\s+history)\b", low):
        return DesktopIntent(action="clipboard_history", raw_text=cleaned, requires_main_thread=True)

    if any(w in low for w in ("буфер", "clipboard")) and re.search(r"\b(?:верн\w*|восстанов\w*|поставь|достань|restore)\b", low):
        idx = 2
        if re.search(r"\b(?:предпоследн\w*|предыдущ\w*|втору\w*|2-?[юя])\b", low):
            idx = 2
        elif re.search(r"\b(?:последн\w*|перву\w*|1-?[юя])\b", low):
            idx = 1
        elif re.search(r"\b(?:треть\w*|3-?[юя])\b", low):
            idx = 3
        else:
            m_idx = _NUMBER_RE.search(low)
            if m_idx:
                idx = int(m_idx.group(1))
        return DesktopIntent(
            action="clipboard_restore",
            params={"index": idx},
            raw_text=cleaned,
            requires_main_thread=True,
        )

    if re.search(r"\b(?:откат\w*|отмен\w*|верн\w*)\b", low) and re.search(
        r"\b(?:разбор\w*|сортировк\w*|загрузк\w*|файлы\s+обратно|organize)\b", low
    ):
        return DesktopIntent(action="undo_organize", raw_text=cleaned)

    if re.search(r"\b(?:разбер\w*|навед\w*\s+порядок|отсортиру\w*|рассортиру\w*|упорядоч\w*|organize)\b", low) and re.search(
        r"\b(?:загрузк\w*|downloads|рабоч\w*\s+стол\w*|desktop|папк\w*)\b", low
    ):
        target = "downloads"
        if re.search(r"\b(?:рабоч\w*\s+стол\w*|desktop)\b", low):
            target = "desktop"
        else:
            m_path = re.search(r"((?:~|[A-Za-z]:\\|/)[^\s\"']+)", cleaned)
            if m_path:
                target = m_path.group(1).strip()
        return DesktopIntent(action="organize_directory", params={"target": target}, raw_text=cleaned)

    if re.search(r"\b(?:хвост|последн\w+\s+\d*\s*строк|tail|прочитай\s+(?:лог|файл)|покажи\s+(?:лог|хвост))\b", low):
        fpath = _extract_file_path_token(cleaned)
        if fpath:
            lines_m = re.search(r"последн\w+\s+(\d{1,3})\s+строк", low)
            lines_n = int(lines_m.group(1)) if lines_m else None
            return DesktopIntent(
                action="read_file_tail",
                params={"path": fpath, "lines": lines_n},
                raw_text=cleaned,
            )

    if re.search(r"\b(?:самы\w*\s+(?:тяж[её]л\w*|больш\w*|крупн\w*)\s+файл\w*|топ[-\s]*\d*\s*(?:самых\s+)?(?:тяж[её]л\w*|больш\w*)\s+файл\w*|largest\s+files)\b", low):
        m_lim = re.search(r"топ[-\s]*(\d{1,2})", low)
        limit = int(m_lim.group(1)) if m_lim else 10
        return DesktopIntent(
            action="search_files",
            params={"largest": True, "limit": limit, "days": _extract_days(low), "extension": _extract_extension(low)},
            raw_text=cleaned,
        )

    if re.search(r"\b(?:найд\w*|поищ\w*|покажи|ищи|search)\s+(?:все\s+)?файл\w*\b", low):
        ext = _extract_extension(low)
        days = _extract_days(low)
        min_mb = _extract_min_size_mb(low)
        q_match = re.search(r"[\"«']([^\"»']{2,80})[\"»']", cleaned)
        query = q_match.group(1).strip() if q_match else ""
        if not query and not ext and days is None and min_mb is None:
            after = re.sub(r"^.*?\bфайл\w*\s+", "", cleaned, flags=re.IGNORECASE)
            after = re.sub(r"\b(?:с\s+именем|по\s+имени|название\w*|в\s+загрузках|на\s+компе|на\s+пк)\b", "", after, flags=re.IGNORECASE).strip(" .!?")
            if after and len(after) <= 60:
                query = after
        if query or ext or days is not None or min_mb is not None:
            return DesktopIntent(
                action="search_files",
                params={"query": query, "extension": ext, "days": days, "min_size_mb": min_mb, "largest": False},
                raw_text=cleaned,
            )

    if re.search(r"\b(?:кто\s+(?:занимает|держит|слушает|сидит\s+на)|что\s+(?:на|занимает|слушает)|проверь|покажи)\s+порт\w*\s*:?\s*(\d{1,5})\b", low) or re.search(
        r"\bпорт\w*\s*:?\s*(\d{1,5})\s+(?:кто|кем|занят|свободен)\b", low
    ):
        m_port = re.search(r"\bпорт\w*\s*:?\s*(\d{1,5})\b", low)
        if m_port:
            return DesktopIntent(action="port_owner", params={"port": int(m_port.group(1))}, raw_text=cleaned)

    if re.search(r"\b(?:docker|докер\w*)\b", low) and re.search(
        r"\b(?:статус|контейнер\w*|запущен\w*|список|покажи|ps|работает|жив\w*)\b", low
    ):
        return DesktopIntent(action="docker_status", raw_text=cleaned)

    if re.search(r"\b(?:убей|заверш\w*|прибей|кил\w*|kill)\s+(?:принудительно\s+)?(?:процесс\w*|pid)\b", low) or re.search(
        r"\b(?:принудительно\s+)?(?:убей|заверш\w*)\s+процесс\w*\b", low
    ):
        force = bool(re.search(r"\b(?:принудительно|жёстко|жестко|force|sigkill|-9)\b", low))
        m_pid = re.search(r"\bpid\s*:?\s*(\d+)\b", low)
        if m_pid:
            target = m_pid.group(1)
        else:
            tail = re.sub(
                r"^.*?\b(?:процесс\w*|pid)\b",
                "",
                cleaned,
                count=1,
                flags=re.IGNORECASE,
            )
            tail = re.sub(r"\b(?:принудительно|жёстко|жестко|force|пожалуйста)\b", "", tail, flags=re.IGNORECASE)
            target = tail.strip(" :\"'«».,!?")
        if target:
            return DesktopIntent(
                action="kill_process",
                params={"target": target, "force": force},
                raw_text=cleaned,
            )

    if re.search(r"\b(?:кто|что)\s+(?:жр[её]т|ест|занимает|грузит|нагружает)\s+(?:больше\s+всего\s+)?(?:память|оперативк\w*|озу|ram)\b", low) or re.search(
        r"\b(?:топ|список|покажи)\s+(?:процесс\w*\s+)?(?:по\s+)?(?:памяти|оперативк\w*|озу|ram)\b", low
    ):
        return DesktopIntent(action="top_processes", params={"sort_by": "ram"}, raw_text=cleaned)

    if re.search(r"\b(?:кто|что)\s+(?:жр[её]т|ест|грузит|нагружает)\s+(?:больше\s+всего\s+)?(?:процессор|цпу|цп|проц|cpu)\b", low) or re.search(
        r"\b(?:топ|список|покажи)\s+(?:процесс\w*\s+)?(?:по\s+)?(?:процессор\w*|цпу|цп|cpu)\b", low
    ):
        return DesktopIntent(action="top_processes", params={"sort_by": "cpu"}, raw_text=cleaned)

    if re.search(r"\b(?:сколько\s+(?:свободного\s+)?места\s+на\s+диск\w*|место\s+на\s+диск\w*|свободн\w+\s+мест\w*\s+на\s+диск\w*|проверь\s+диск\w*|занято\s+на\s+диск\w*|disk\s+usage)\b", low):
        return DesktopIntent(action="disk_usage", raw_text=cleaned)

    if re.search(r"\b(?:режим\s+кодинга|сцен\w*\s+кодинга|coding\s+scene|coding\s+mode)\b", low):
        return DesktopIntent(action="apply_scene", params={"scene": "coding"}, raw_text=cleaned)

    if re.search(r"\b(?:чистый\s+стол|сцен\w*\s+чистый\s+стол|clean\s+desk)\b", low):
        return DesktopIntent(action="apply_scene", params={"scene": "clean_desk"}, raw_text=cleaned)

    if re.search(r"\b(?:режим\s+фокуса|сцен\w*\s+фокуса|focus\s+mode|focus\s+scene)\b", low):
        return DesktopIntent(action="apply_scene", params={"scene": "focus"}, raw_text=cleaned)

    if re.search(r"\b(?:список\s+окон|открытые\s+окна|какие\s+окна\s+открыты|покажи\s+окна|list\s+windows)\b", low):
        return DesktopIntent(action="list_windows", raw_text=cleaned)

    if re.search(r"\b(?:сверни\s+вс[её]\s+лишн\w*|сверни\s+лишние\s+окна|сверни\s+вс[её]\s+кроме)\b", low):
        return DesktopIntent(action="minimize_others", raw_text=cleaned)

    m_tile = re.search(
        r"\b(?:разложи|поставь\s+рядом)\s+([^\n,]+?)\s+(?:и|с)\s+([^\n,]+?)(?:\s+(?:слева|справа|по\s+сторонам|рядом).*)?$",
        cleaned,
        re.IGNORECASE,
    )
    if m_tile and not re.search(r"\b(?:файл|загрузк|папк)\b", low):
        left_q = m_tile.group(1).strip(" \"'«»")
        right_q = m_tile.group(2).strip(" \"'«»")
        if left_q and right_q:
            return DesktopIntent(
                action="tile_windows",
                params={"left": left_q, "right": right_q},
                raw_text=cleaned,
            )

    m_mon = re.search(
        r"\b(?:перенес\w*|перекин\w*|отправ\w*)\s+окн\w*\s+(.+?)\s+на\s+(?:(второй|первый|третий|\d+)[-\s]*(?:й|ой|ий)?\s+)?монитор\b",
        cleaned,
        re.IGNORECASE,
    )
    if m_mon:
        win_q = m_mon.group(1).strip(" \"'«»")
        mon_tok = (m_mon.group(2) or "2").lower()
        mon_map = {"первый": 0, "второй": 1, "третий": 2}
        mon_idx = mon_map.get(mon_tok, max(0, int(mon_tok) - 1) if mon_tok.isdigit() else 1)
        if win_q:
            return DesktopIntent(
                action="move_window_monitor",
                params={"query": win_q, "monitor_index": mon_idx},
                raw_text=cleaned,
            )

    m_focus = re.search(r"\b(?:переключись\s+на|активируй|выведи|покажи)\s+окн\w*\s+(.+)$", cleaned, re.IGNORECASE)
    if m_focus:
        win_q = m_focus.group(1).strip(" \"'«».,!?")
        if win_q:
            return DesktopIntent(action="focus_window", params={"query": win_q}, raw_text=cleaned)

    if re.search(r"\b(?:выключ\w*|отключ\w*|останов\w*|стоп|хватит|stop)\b", low) and re.search(
        r"\b(?:кофеин\w*|caffeine)\b", low
    ) or re.search(r"\bможно\s+гасить\s+экран\b", low):
        return DesktopIntent(action="caffeine_off", raw_text=cleaned)

    if re.search(r"\b(?:не\s+гаси\s+экран|режим\s+кофеин\w*|включ\w*\s+кофеин\w*|не\s+давай\s+(?:экрану|пк|компу)\s+(?:уснуть|гаснуть)|keep\s+screen\s+awake|caffeine)\b", low):
        return DesktopIntent(
            action="caffeine_on",
            params={"minutes": _extract_minutes(low)},
            raw_text=cleaned,
        )

    if not _SMART_HOME_LIGHT_RE.search(low) and (
        re.search(r"\b(?:яркость\s+(?:экрана|монитора|дисплея)|(?:экрана|монитора|дисплея)\s+яркость|screen\s+brightness)\b", low)
        or re.search(r"\b(?:сделай|поставь|установи|подними|увеличь|прибавь|уменьши|убавь|снизь)\s+(?:экран\s+)?(?:ярче|темнее|яркость)\b", low)
    ):
        if re.search(r"\b(?:какая|текущ\w*|сколько|проверь|покажи)\b", low):
            return DesktopIntent(action="brightness_get", raw_text=cleaned)
        num_m = re.search(r"\b(\d{1,3})\s*%?", low)
        if re.search(r"\b(?:ярче|прибавь|увеличь|подними|выше|\+)\b", low):
            step = int(num_m.group(1)) if num_m else 15
            return DesktopIntent(action="brightness_adjust", params={"delta": abs(step)}, raw_text=cleaned)
        if re.search(r"\b(?:темнее|убавь|уменьши|снизь|ниже|-)\b", low):
            step = int(num_m.group(1)) if num_m else 15
            return DesktopIntent(action="brightness_adjust", params={"delta": -abs(step)}, raw_text=cleaned)
        if num_m:
            return DesktopIntent(action="brightness_set", params={"percent": int(num_m.group(1))}, raw_text=cleaned)

    if re.search(r"\b(?:устройств\w*\s+вывода|список\s+аудио\w*|какие\s+аудиоустройств\w*|доступн\w+\s+аудио\w*|audio\s+outputs)\b", low):
        return DesktopIntent(action="audio_list", raw_text=cleaned)

    if re.search(r"\b(?:переключ\w*|перевед\w*|вывед\w*|поставь|switch)\b", low) and re.search(
        r"\b(?:наушник\w*|гарнитур\w*|колонк\w*|динамик\w*|headphones|speakers)\b", low
    ):
        target = "headphones" if re.search(r"\b(?:наушник\w*|гарнитур\w*|headphones)\b", low) else "speakers"
        return DesktopIntent(action="audio_switch", params={"target": target}, raw_text=cleaned)

    if re.search(r"\b(?:микрофон\w*|микро|mic)\b", low):
        if re.search(r"\b(?:выключ\w*|отключ\w*|замут\w*|приглуш\w*|mute)\b", low) and not re.search(r"\b(?:размут\w*|unmute)\b", low):
            return DesktopIntent(action="mic_mute", params={"muted": True}, raw_text=cleaned)
        if re.search(r"\b(?:включ\w*|размут\w*|верн\w*|unmute)\b", low):
            return DesktopIntent(action="mic_mute", params={"muted": False}, raw_text=cleaned)

    if re.search(r"\b(?:медиа|playerctl|плеер\w*|видео\s+в\s+браузер\w*|ролик\s+в\s+браузер\w*)\b", low):
        if re.search(r"\b(?:статус|что\s+играет|метаданн\w*|status)\b", low):
            return DesktopIntent(action="media_control", params={"command": "status"}, raw_text=cleaned)
        if re.search(r"\b(?:пауз\w*|плей|продолж\w*|play|pause)\b", low):
            return DesktopIntent(action="media_control", params={"command": "play_pause"}, raw_text=cleaned)
        if re.search(r"\b(?:дальше|следующ\w*|next)\b", low):
            return DesktopIntent(action="media_control", params={"command": "next"}, raw_text=cleaned)
        if re.search(r"\b(?:назад|предыдущ\w*|prev\w*)\b", low):
            return DesktopIntent(action="media_control", params={"command": "previous"}, raw_text=cleaned)

    return None
