"""
core/nlp/generative/media_provider.py
Сервис генерации изображений и музыки через API RouterAI:
- Модель изображений: google/gemini-nano-banana-2.1 (Text-to-Image, Image-to-Image)
- Модель музыки: google/lyria-3-pro-preview (48kHz стерео, генерация по тексту и визуальному референсу)
"""

import os
import base64
import re
from datetime import datetime
import requests

from core.logger import get_logger, get_trace_id
from core.utils.config import get_api_key, load_config, get_user_data_path
from core.utils.attachments import parse_attached_files
from services.usage_tracker import get_usage_tracker

logger = get_logger("media_provider")

ROUTERAI_BASE_URL = "https://routerai.ru/api/v1"
IMAGE_MODEL = "google/gemini-nano-banana-2.1"
MUSIC_MODEL = "google/lyria-3-pro-preview"


class MediaProvider:
    """Провайдер генерации медиаконтента (изображения и аудио) через шлюз RouterAI."""

    def __init__(self):
        self.base_url = ROUTERAI_BASE_URL.rstrip("/")

    def _get_api_key(self) -> str:
        cfg = load_config()
        return get_api_key("routerai", cfg=cfg) or get_api_key("openrouter", cfg=cfg)

    def is_available(self) -> bool:
        """Проверяет, подключен ли рабочий ключ RouterAI или OpenRouter."""
        return bool(self._get_api_key())

    def _get_storage_dirs(self) -> tuple[str, str]:
        img_dir = get_user_data_path("generated", "images")
        aud_dir = get_user_data_path("generated", "audio")
        os.makedirs(img_dir, exist_ok=True)
        os.makedirs(aud_dir, exist_ok=True)
        return img_dir, aud_dir

    @staticmethod
    def _check_media_budget(source: str = "studio") -> None:
        tracker = get_usage_tracker()
        budget_ok, budget_msg = tracker.check_budget(source=source)
        if not budget_ok:
            tracker.notify_budget_alert(budget_msg)
            raise RuntimeError(budget_msg)

    @staticmethod
    def _record_media_usage(data: dict, model_slug: str, source: str = "studio") -> None:
        try:
            get_usage_tracker().record_from_response_payload(
                data,
                source=source,
                slot="uchuu",
                model_slug=model_slug,
                trace_id=get_trace_id(),
            )
        except Exception as exc:
            logger.debug("[MediaProvider] Usage tracking skipped: %s", exc)

    @staticmethod
    def _extract_http_error_message(resp) -> str:
        err_msg = resp.text
        try:
            err_json = resp.json()
            err_msg = err_json.get("error", {}).get("message", err_msg)
        except Exception as parse_err:
            logger.debug("[MediaProvider] Error JSON decode skipped: %s", parse_err)
        return str(err_msg)

    def _encode_image_file(self, file_path: str) -> str:
        """Кодирует файл изображения в Data URI: data:image/...;base64,..."""
        if not file_path or not os.path.exists(file_path):
            return ""
        ext = os.path.splitext(file_path)[1].lower()
        mime = "image/png"
        if ext in (".jpg", ".jpeg"):
            mime = "image/jpeg"
        elif ext == ".webp":
            mime = "image/webp"
        elif ext == ".gif":
            mime = "image/gif"

        try:
            with open(file_path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("utf-8")
            return f"data:{mime};base64,{b64}"
        except Exception as e:
            logger.error("[MediaProvider Encode Error]: %s", e)
            return ""

    def generate_image(self, prompt: str, ref_image_path: str | None = None) -> str:
        """
        Генерация изображения по текстовому промпту (и опциональному референсу).
        Возвращает путь к сохраненному локальному файлу (PNG).
        """
        api_key = self._get_api_key()
        if not api_key:
            raise ValueError("Подключи ключ RouterAI в настройках Акиры, чтобы генерировать изображения.")

        clean_prompt = (prompt or "").strip()
        if not clean_prompt and not ref_image_path:
            raise ValueError("Опиши, что нарисовать.")

        effective_prompt = build_akira_self_portrait_prompt(clean_prompt) if clean_prompt else ""

        self._check_media_budget(source="studio")

        img_dir, _ = self._get_storage_dirs()
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target_filename = f"img_{timestamp}.png"
        target_path = os.path.join(img_dir, target_filename)

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/RaccoonKa/Akira",
            "X-Title": "Akira Desktop Studio"
        }

        messages_content = []
        if effective_prompt:
            messages_content.append({"type": "text", "text": effective_prompt})

        for ref_path in parse_attached_files(ref_image_path):
            if os.path.exists(ref_path):
                data_uri = self._encode_image_file(ref_path)
                if data_uri:
                    messages_content.append({"type": "image_url", "image_url": {"url": data_uri}})

        chat_payload = {
            "model": IMAGE_MODEL,
            "messages": [{"role": "user", "content": messages_content}],
            "modalities": ["image", "text"]
        }

        chat_url = f"{self.base_url}/chat/completions"
        resp = requests.post(chat_url, headers=headers, json=chat_payload, timeout=90)
        if resp.status_code == 200:
            data = resp.json()
            self._record_media_usage(data, IMAGE_MODEL, source="studio")
            if self._extract_and_save_image(data, target_path):
                return target_path
            choices = data.get("choices", []) if isinstance(data, dict) else []
            refusal_text = ""
            if choices and isinstance(choices[0], dict):
                refusal_text = str(choices[0].get("message", {}).get("content", "") or "").strip()
            if refusal_text:
                raise RuntimeError(f"Модель не вернула изображение: {refusal_text[:200]}")
            raise RuntimeError("API вернуло ответ без изображения (возможно, сработал фильтр безопасности).")

        if resp.status_code not in (400, 404, 405, 501):
            err_msg = self._extract_http_error_message(resp)
            raise RuntimeError(f"Ошибка генерации изображения ({resp.status_code}): {err_msg}")

        logger.warning(
            "[MediaProvider] Chat endpoint returned HTTP %s, falling back to /images.",
            resp.status_code,
        )
        images_url = f"{self.base_url}/images"
        images_payload = {
            "model": IMAGE_MODEL,
            "prompt": effective_prompt,
            "n": 1,
            "response_format": "b64_json"
        }
        resp = requests.post(images_url, headers=headers, json=images_payload, timeout=90)
        if resp.status_code != 200:
            err_msg = self._extract_http_error_message(resp)
            raise RuntimeError(f"Ошибка генерации изображения ({resp.status_code}): {err_msg}")

        data = resp.json()
        self._record_media_usage(data, IMAGE_MODEL, source="studio")
        saved = self._extract_and_save_image(data, target_path)
        if not saved:
            raise RuntimeError("API не вернуло данных изображения.")

        return target_path

    def _extract_and_save_image(self, data: dict, target_path: str) -> bool:
        """Извлекает base64 или URL изображения из структуры ответа и сохраняет на диск."""
        # А: data: [ { b64_json / url } ]
        items = data.get("data", [])
        if items and isinstance(items, list):
            first = items[0]
            if "b64_json" in first and first["b64_json"]:
                raw_bytes = base64.b64decode(first["b64_json"])
                with open(target_path, "wb") as f:
                    f.write(raw_bytes)
                return True
            if "url" in first and first["url"]:
                img_resp = requests.get(first["url"], timeout=30)
                if img_resp.status_code == 200:
                    with open(target_path, "wb") as f:
                        f.write(img_resp.content)
                    return True

        # Б: choices / candidates parts (inline_data или data_uri в тексте)
        choices = data.get("choices", [])
        if choices:
            msg = choices[0].get("message", {})
            content = msg.get("content", "")
            # Ищем data:image/...;base64,...
            match = re.search(r'data:image/[a-zA-Z]+;base64,([A-Za-z0-9+/=]+)', str(content))
            if match:
                raw_bytes = base64.b64decode(match.group(1))
                with open(target_path, "wb") as f:
                    f.write(raw_bytes)
                return True

            # Ищем прямой URL на картинку в ответе
            url_match = re.search(r'https?://\S+\.(?:png|jpg|jpeg|webp)', str(content))
            if url_match:
                img_resp = requests.get(url_match.group(0), timeout=30)
                if img_resp.status_code == 200:
                    with open(target_path, "wb") as f:
                        f.write(img_resp.content)
                    return True

            # Проверяем вложения / media блоки
            media = msg.get("media", []) or msg.get("images", [])
            if media and isinstance(media, list):
                m0 = media[0]
                if isinstance(m0, str) and len(m0) > 100:
                    raw_bytes = base64.b64decode(m0)
                    with open(target_path, "wb") as f:
                        f.write(raw_bytes)
                    return True

        return False

    def generate_music(self, prompt: str, ref_image_path: str | None = None) -> str:
        """
        Генерация музыки и песен через Google Lyria 3 Pro Preview (48kHz стерео).
        Возвращает путь к сохраненному локальному файлу (MP3).
        """
        api_key = self._get_api_key()
        if not api_key:
            raise ValueError("Подключи ключ RouterAI в настройках Акиры, чтобы сочинять музыку.")

        clean_prompt = (prompt or "").strip()
        if not clean_prompt and not ref_image_path:
            raise ValueError("Опиши стиль, жанр или настроение трека.")

        self._check_media_budget(source="studio")

        _, aud_dir = self._get_storage_dirs()
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target_filename = f"track_{timestamp}.mp3"
        target_path = os.path.join(aud_dir, target_filename)

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/RaccoonKa/Akira",
            "X-Title": "Akira Desktop Studio"
        }

        messages_content = []
        if clean_prompt:
            messages_content.append({"type": "text", "text": clean_prompt})

        for ref_path in parse_attached_files(ref_image_path):
            if os.path.exists(ref_path):
                data_uri = self._encode_image_file(ref_path)
                if data_uri:
                    messages_content.append({"type": "image_url", "image_url": {"url": data_uri}})

        payload = {
            "model": MUSIC_MODEL,
            "messages": [{"role": "user", "content": messages_content}],
            "modalities": ["audio", "text"]
        }

        url = f"{self.base_url}/chat/completions"
        resp = requests.post(url, headers=headers, json=payload, timeout=140)
        if resp.status_code != 200:
            err_msg = self._extract_http_error_message(resp)
            raise RuntimeError(f"Ошибка генерации музыки ({resp.status_code}): {err_msg}")

        data = resp.json()
        self._record_media_usage(data, MUSIC_MODEL, source="studio")
        saved = self._extract_and_save_audio(data, target_path)
        if not saved:
            raise RuntimeError("API не вернуло аудиоданных для трека.")

        return target_path

    def _extract_and_save_audio(self, data: dict, target_path: str) -> bool:
        """Извлекает base64 или URL аудио из структуры ответа и сохраняет на диск."""
        # 1. Проверяем output_audio или audio_data
        output_audio = data.get("output_audio") or data.get("audio")
        if output_audio and isinstance(output_audio, dict):
            b64 = output_audio.get("data")
            if b64:
                with open(target_path, "wb") as f:
                    f.write(base64.b64decode(b64))
                return True

        # 2. Проверяем choices message
        choices = data.get("choices", [])
        if choices:
            msg = choices[0].get("message", {})

            # Аудио в отдельном поле message.audio
            audio_obj = msg.get("audio")
            if audio_obj and isinstance(audio_obj, dict):
                b64 = audio_obj.get("data")
                if b64:
                    with open(target_path, "wb") as f:
                        f.write(base64.b64decode(b64))
                    return True

            content = msg.get("content", "")
            # Ищем data:audio/...;base64,...
            match = re.search(r'data:audio/[a-zA-Z0-9]+;base64,([A-Za-z0-9+/=]+)', str(content))
            if match:
                with open(target_path, "wb") as f:
                    f.write(base64.b64decode(match.group(1)))
                return True

            # Прямой URL на mp3/wav
            url_match = re.search(r'https?://\S+\.(?:mp3|wav|ogg|m4a)', str(content))
            if url_match:
                aud_resp = requests.get(url_match.group(0), timeout=60)
                if aud_resp.status_code == 200:
                    with open(target_path, "wb") as f:
                        f.write(aud_resp.content)
                    return True

            # Проверяем multipart steps / parts
            steps = data.get("steps", [])
            for step in steps:
                for c in step.get("content", []):
                    if c.get("type") in ("audio", "audio/mp3", "audio/mpeg") and c.get("data"):
                        with open(target_path, "wb") as f:
                            f.write(base64.b64decode(c["data"]))
                        return True

        return False


_IMAGE_DIRECT_VERBS_RE = re.compile(
    r"\b(?:нарисуй|рисуй|дорисуй|перерисуй|отрисуй|изобрази|визуализируй|отрендери|"
    r"draw|paint|sketch|illustrate|render)\b",
    re.IGNORECASE,
)

_MEDIA_CREATE_VERBS_RE = re.compile(
    r"\b(?:нарисуй|рисуй|дорисуй|перерисуй|отрисуй|изобрази|визуализируй|отрендери|"
    r"сочини|напиши|сгенерируй|сделай|создай|сотвори|сбацай|набросай|придумай|запиши|сыграй|"
    r"стилизуй|преврати|"
    r"draw|paint|sketch|illustrate|render|compose|generate|create|make|write|produce)\b",
    re.IGNORECASE,
)

_IMAGE_NOUNS_RE = re.compile(
    r"\b(?:картинк[а-яё]*|арт[а-яё]*|изображен[а-яё]*|фото(?:граф[а-яё]*)?|"
    r"иллюстрац[а-яё]*|логотип[а-яё]*|лого|обои|аватар[а-яё]*|портрет[а-яё]*|"
    r"пейзаж[а-яё]*|постер[а-яё]*|обложк[а-яё]*|рисун[а-яё]*|эскиз[а-яё]*|"
    r"концепт[а-яё]*|стикер[а-яё]*|иконк[а-яё]*|баннер[а-яё]*|превью|"
    r"image|picture|pic|art|artwork|illustration|logo|wallpaper|avatar|portrait|poster|photo|cover)\b",
    re.IGNORECASE,
)

_MUSIC_NOUNS_RE = re.compile(
    r"\b(?:музык[а-яё]*|трек[а-яё]*|мелод[а-яё]*|песн[а-яё]*|песенк[а-яё]*|"
    r"бит(?:ок|ы|ов|а|у|ом|е)?|минус(?:овк[а-яё]*)?|саундтрек[а-яё]*|инструментал[а-яё]*|"
    r"композиц[а-яё]*|аудио(?:трек[а-яё]*)?|синтвейв[а-яё]*|лоуфай[а-яё]*|эмбиент[а-яё]*|"
    r"synthwave|lo-fi|lofi|ambient|music|track|song|melody|beat|soundtrack|instrumental|audio)\b",
    re.IGNORECASE,
)

_NON_MEDIA_CODE_OR_LYRICS_RE = re.compile(
    r"\b(?:код|скрипт|функци[а-яё]*|класс[а-яё]*|алгоритм[а-яё]*|программ[а-яё]*|"
    r"mermaid|svg|html|css|python|javascript|typescript|sql|ascii|"
    r"диаграмм[а-яё]*|блок-?схем[а-яё]*|график[а-яё]*|таблиц[а-яё]*|схем[а-яё]*|"
    r"текст\s+песни|слова\s+(?:для\s+)?песни|стихи|аккорд[а-яё]*|табулатур[а-яё]*)\b",
    re.IGNORECASE,
)

_INFO_OR_PLAYBACK_RE = re.compile(
    r"^(?:как|почему|зачем|что\s+такое|что\s+на|опиши|объясни|расскажи|прочитай|распознай|"
    r"переведи|посоветуй|порекомендуй|назови|какая|какой|какие|сколько|"
    r"включи|поставь|выключи|останови|пауза|стоп|переключи|найди|поищи|скачай|лайк|"
    r"how\s+to|what\s+is|explain|describe)\b",
    re.IGNORECASE,
)

_DIRECT_MUSIC_PHRASE_RE = re.compile(
    r"^(?:музык[а-яё]*|трек[а-яё]*|песн[а-яё]*|мелод[а-яё]*|бит[а-яё]*|саундтрек[а-яё]*|"
    r"синтвейв[а-яё]*|эмбиент[а-яё]*|synthwave|lofi|lo-fi|ambient)\s+"
    r"(?:в\s+стиле|про|о|для|на\s+тему|с|под)\b",
    re.IGNORECASE,
)


def detect_media_generation_intent(text: str) -> str | None:
    clean = str(text or "").strip()
    if not clean or len(clean) < 4:
        return None

    has_create_verb = bool(_MEDIA_CREATE_VERBS_RE.search(clean))
    has_direct_image_verb = bool(_IMAGE_DIRECT_VERBS_RE.search(clean))
    has_image_noun = bool(_IMAGE_NOUNS_RE.search(clean))
    has_music_noun = bool(_MUSIC_NOUNS_RE.search(clean))

    if _NON_MEDIA_CODE_OR_LYRICS_RE.search(clean):
        return None

    if _INFO_OR_PLAYBACK_RE.search(clean) and not has_create_verb:
        return None

    if has_direct_image_verb:
        if has_music_noun and not has_image_noun:
            return "music"
        return "image"

    if has_create_verb and has_image_noun:
        if has_music_noun and not re.search(r"\b(?:обложк|арт|картинк|иллюстрац|постер|фото)\b", clean, re.IGNORECASE):
            return "music"
        return "image"

    if has_create_verb and has_music_noun:
        return "music"

    if _DIRECT_MUSIC_PHRASE_RE.search(clean) and not _INFO_OR_PLAYBACK_RE.search(clean):
        return "music"

    if re.search(r"\bсделай\s+в\s+стиле\b", clean, re.IGNORECASE) and not has_music_noun:
        return "image"

    return None


AKIRA_SELF_PORTRAIT_BASE_ANCHOR = (
    "young woman with warm golden-amber eyes, long straight sleek dark nearly black hair "
    "smoothly fading into light ash-beige tips, wearing earrings"
)
AKIRA_OUTFIT_PAJAMAS = "white pajamas with a black green-eyed cat print on the chest"
AKIRA_OUTFIT_EVENING = "elegant evening dress"
AKIRA_OUTFIT_HOODIE = "oversized black hoodie with a small ginger cat print"

_SELF_PORTRAIT_INTENT_RE = re.compile(
    r"(?:"
    r"\b(?:нарисуй|рисуй|изобрази|покажи|сделай|сгенерируй|создай|набросай|отрисуй)\s+(?:мне\s+)?себя\b|"
    r"\bавтопортрет[а-яё]*\b|"
    r"\b(?:твой|свой)\s+(?:портрет|арт|образ|рисунок)\b|"
    r"\b(?:твоё|твое|своё|свое)\s+(?:фото|селфи|изображение)\b|"
    r"\b(?:твою|свою)\s+(?:аватарк[уи]|фотк[уи]|картинк[уи])\b|"
    r"\bкак\s+ты\s+выглядишь\b|"
    r"\b(?:арт|портрет|фото|картинк[уа]|рисунок|изображение|селфи)\s+с\s+тобой\b|"
    r"\b(?:нарисуй|изобрази|портрет|арт|фото|селфи|аватар[а-яё]*)\s+(?:девушк[уи]\s+)?акир[уыеа]\b|"
    r"\b(?:draw|paint|sketch|generate)\s+yourself\b|"
    r"\bself[- ]?portrait\b|"
    r"\b(?:portrait|art|artwork|photo|picture|image)\s+of\s+akira\b|"
    r"\byour\s+portrait\b|"
    r"\bhow\s+you\s+look\b"
    r")",
    re.IGNORECASE,
)

_EXPLICIT_USER_OUTFIT_RE = re.compile(
    r"(?:"
    r"\bв\s+(?:[а-яё-]+\s+){0,2}(?:куртк[а-яё]*|пальто|свитер[а-яё]*|рубашк[а-яё]*|"
    r"футболк[а-яё]*|шорт[а-яё]*|юбк[а-яё]*|костюм[а-яё]*|кимоно|брон[еияю][а-яё]*|"
    r"доспех[а-яё]*|форм[еу][а-яё]*|купальник[а-яё]*|плащ[а-яё]*|кардиган[а-яё]*|"
    r"толстовк[а-яё]*|жилет[а-яё]*|комбинезон[а-яё]*|джинс[а-яё]*|сарафан[а-яё]*|"
    r"топ[еа]?|майк[а-яё]*|худи|пижам[а-яё]*|плать[а-яё]*|халат[а-яё]*|шуб[а-яё]*|"
    r"пуховик[а-яё]*|брюк[а-яё]*|косух[а-яё]*)\b|"
    r"\b(?:wearing|dressed\s+in|in\s+a|in\s+an)\s+(?:[a-z-]+\s+){0,2}"
    r"(?:jacket|coat|sweater|shirt|t-shirt|shorts|skirt|suit|kimono|armor|uniform|"
    r"swimsuit|cloak|cardigan|hoodie|pajamas|dress|jeans|gown|blazer|robe)\b"
    r")",
    re.IGNORECASE,
)

_NIGHT_HOME_SCENE_RE = re.compile(
    r"\b(?:перед\s+сном|ноч[ьюи][а-яё]*|спящ[а-яё]*|спишь|в\s+кроват[ие]|в\s+постел[ие]|"
    r"дома|домашн[а-яё]*|утром\s+в\s+кроват[ие]|пижамн[а-яё]*|"
    r"bedtime|night|sleep(?:ing)?|pajama|at\s+home)\b",
    re.IGNORECASE,
)

_EVENING_FORMAL_SCENE_RE = re.compile(
    r"\b(?:вечерн[а-яё]*|на\s+вечеринк[еу]|на\s+бал[у]?|торжественн[а-яё]*|"
    r"на\s+свидани[ие]|в\s+ресторан[е]?|на\s+красной\s+дорожк[е]|праздничн[а-яё]*|"
    r"evening|gala|party|formal|red\s+carpet|ballroom|date\s+night)\b",
    re.IGNORECASE,
)


def is_akira_self_portrait_prompt(prompt: str) -> bool:
    clean = str(prompt or "").strip()
    if not clean:
        return False
    return bool(_SELF_PORTRAIT_INTENT_RE.search(clean))


def build_akira_self_portrait_prompt(prompt: str) -> str:
    clean = str(prompt or "").strip()
    if not clean or not is_akira_self_portrait_prompt(clean):
        return clean
    if AKIRA_SELF_PORTRAIT_BASE_ANCHOR in clean:
        return clean

    anchor_parts = [AKIRA_SELF_PORTRAIT_BASE_ANCHOR]
    if not _EXPLICIT_USER_OUTFIT_RE.search(clean):
        if _NIGHT_HOME_SCENE_RE.search(clean):
            anchor_parts.append(f"wearing {AKIRA_OUTFIT_PAJAMAS}")
        elif _EVENING_FORMAL_SCENE_RE.search(clean):
            anchor_parts.append(f"wearing {AKIRA_OUTFIT_EVENING}")
        else:
            anchor_parts.append(f"wearing {AKIRA_OUTFIT_HOODIE}")

    visual_anchor = ", ".join(anchor_parts)
    return f"{clean}\n\n[Subject visual canon: {visual_anchor}]"


media_provider = MediaProvider()
