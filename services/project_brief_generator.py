import re
import sys
from dataclasses import dataclass, field
from typing import Any, Callable

from openai import OpenAI

from core.logger import get_logger, sanitize_log_text
from core.utils.config import get_api_key, load_config
from services.model_resolver import DEFAULT_SLOT_MODELS, get_model_resolver
from services.usage_tracker import get_usage_tracker

logger = get_logger("project_brief_generator")

DEFAULT_BRIEF_MAX_TOKENS = 1400
DEFAULT_BRIEF_TEMPERATURE = 0.25
DEFAULT_BRIEF_TIMEOUT_SEC = 60.0

BRIEF_SYSTEM_PROMPT = (
    "Ты — строгий технический архитектор-составитель ТЗ. "
    "Отвечай СТРОГО сжатым структурным Markdown на русском языке, без вступлений, воды, эмодзи и ролевых реплик. "
    "Сформируй файл TASK.md ровно с пятью разделами:\n"
    "## 1. Цель проекта и границы MVP\n"
    "Ровно 1 короткий абзац и маркированный список границ MVP.\n"
    "## 2. Рекомендуемая структура папок и файлов\n"
    "Компактное дерево каталогов в блоке ```text ... ```.\n"
    "## 3. Готовое содержимое .gitignore\n"
    "Готовый блок ```gitignore ... ``` под выбранный стек.\n"
    "## 4. Настройка окружения\n"
    "Точные команды под целевую ОС (venv/uv/npm, .env.example, системные зависимости) и краткая пометка для второй ОС.\n"
    "## 5. Правила кода и критерии готовности\n"
    "Короткие правила архитектуры, команды запуска и проверки, что проект работает."
)

_EXTRA_REFUSAL_PATTERNS = (
    re.compile(r"\bi\s+(?:cannot|can't|am\s+unable\s+to|won't)\s+(?:assist|help|fulfill|comply|provide|generate|create)\b", re.IGNORECASE),
    re.compile(r"\bsorry,?\s+(?:but\s+)?i\s+(?:cannot|can't)\b", re.IGNORECASE),
    re.compile(r"\b(?:violates|against)\s+(?:my\s+)?(?:safety|content|usage)\s+polic", re.IGNORECASE),
    re.compile(r"\bизвини(?:те)?,?\s+(?:но\s+)?я\s+не\s+могу\b", re.IGNORECASE),
    re.compile(r"\bне\s+могу\s+(?:помочь|выполнить|создать|подготовить|сгенерировать)\b", re.IGNORECASE),
)

_QUOTA_EXTRA_MARKERS = (
    "429",
    "rate limit",
    "rate_limit",
    "too many requests",
    "insufficient_funds",
    "billing",
    "exceeded your current quota",
    "payment required",
    "out of credits",
)


@dataclass
class BriefGenerationResult:
    markdown: str
    model_used: str
    slot_used: str
    fallback_reason: str = ""
    summary_lines: list[str] = field(default_factory=list)


def is_brief_refusal(text: str) -> bool:
    cleaned = str(text or "").strip()
    if not cleaned:
        return True
    if len(cleaned) <= 500:
        for pat in _EXTRA_REFUSAL_PATTERNS:
            if pat.search(cleaned):
                return True
    return False


def is_brief_quota_or_balance_error(exc: Any = None, status_code: int | None = None) -> bool:
    code = status_code
    if code is None and exc is not None:
        code = getattr(exc, "status_code", None)
        if code is None and getattr(exc, "response", None) is not None:
            code = getattr(exc.response, "status_code", None)
    if code in (402, 429):
        return True
    low = str(exc or "").lower()
    return any(marker in low for marker in _QUOTA_EXTRA_MARKERS)


def build_brief_messages(idea: str, notes: str = "", target_os: str = "") -> list[dict[str, str]]:
    clean_idea = str(idea or "").strip()
    clean_notes = str(notes or "").strip()
    os_hint = str(target_os or "").strip()
    if not os_hint:
        os_hint = "Windows" if sys.platform == "win32" else "Linux"

    parts = [
        f"Целевая ОС: {os_hint}",
        f"Идея проекта: {clean_idea}",
    ]
    if clean_notes:
        parts.append(f"Дополнительные заметки пользователя: {clean_notes}")
    user_payload = "\n".join(parts)

    return [
        {"role": "system", "content": BRIEF_SYSTEM_PROMPT},
        {"role": "user", "content": user_payload},
    ]


def extract_summary_lines(markdown: str, max_lines: int = 4) -> list[str]:
    lines: list[str] = []
    in_code_block = False
    for raw in str(markdown or "").splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_code_block = not in_code_block
            continue
        if in_code_block or not line:
            continue
        if line.startswith("#"):
            continue
        cleaned = re.sub(r"^[-*•\d.)]+\s*", "", line).strip()
        cleaned = cleaned.replace("**", "").replace("`", "")
        if len(cleaned) >= 10:
            lines.append(cleaned[:140])
        if len(lines) >= max_lines:
            break
    return lines


def _build_offline_template_brief(idea: str, notes: str, target_os: str) -> str:
    os_label = target_os or ("Windows" if sys.platform == "win32" else "Linux")
    notes_line = f"\n- Дополнительные требования: {notes.strip()}" if notes.strip() else ""
    venv_cmd = (
        "python -m venv .venv\n.venv\\Scripts\\activate\npip install -r requirements.txt"
        if os_label.lower().startswith("win")
        else "python3 -m venv .venv\nsource .venv/bin/activate\npip install -r requirements.txt"
    )
    alt_note = (
        "Для Linux: `python3 -m venv .venv && source .venv/bin/activate`."
        if os_label.lower().startswith("win")
        else "Для Windows: `python -m venv .venv && .venv\\Scripts\\activate`."
    )
    return (
        f"# TASK: {idea.strip()}\n\n"
        f"## 1. Цель проекта и границы MVP\n"
        f"Реализовать рабочий MVP проекта: {idea.strip()}.\n\n"
        f"- Базовый функционал без избыточной сложности{notes_line}\n"
        f"- Автоматические тесты ключевых сценариев\n"
        f"- Чёткая инструкция запуска в README.md\n\n"
        f"## 2. Рекомендуемая структура папок и файлов\n"
        f"```text\n"
        f".\n"
        f"├── src/\n"
        f"├── tests/\n"
        f"├── .env.example\n"
        f"├── .gitignore\n"
        f"├── README.md\n"
        f"└── TASK.md\n"
        f"```\n\n"
        f"## 3. Готовое содержимое .gitignore\n"
        f"```gitignore\n"
        f"__pycache__/\n"
        f"*.py[cod]\n"
        f".venv/\n"
        f"venv/\n"
        f"node_modules/\n"
        f".env\n"
        f".env.*\n"
        f"!.env.example\n"
        f"dist/\n"
        f"build/\n"
        f"*.log\n"
        f"```\n\n"
        f"## 4. Настройка окружения\n"
        f"Целевая ОС: **{os_label}**\n\n"
        f"```bash\n"
        f"{venv_cmd}\n"
        f"```\n\n"
        f"{alt_note}\n"
        f"Создай `.env.example` с перечнем всех переменных окружения (без секретов).\n\n"
        f"## 5. Правила кода и критерии готовности\n"
        f"- Разделяй бизнес-логику, конфигурацию и точку входа.\n"
        f"- Не храни ключи и секреты в коде.\n"
        f"- Критерий готовности: проект запускается локально без ошибок, все юнит-тесты проходят.\n"
    )


class ProjectBriefGenerator:
    CASCADE_ORDER = ("uchuu", "kaiho", "kasumi")

    def __init__(
        self,
        max_tokens: int = DEFAULT_BRIEF_MAX_TOKENS,
        temperature: float = DEFAULT_BRIEF_TEMPERATURE,
        timeout_sec: float = DEFAULT_BRIEF_TIMEOUT_SEC,
        slot_caller: Callable[[str, list[dict[str, str]], int, float], tuple[str, str]] | None = None,
        cfg: dict[str, Any] | None = None,
    ):
        self.max_tokens = max(400, int(max_tokens or DEFAULT_BRIEF_MAX_TOKENS))
        self.temperature = float(temperature)
        self.timeout_sec = float(timeout_sec)
        self._slot_caller = slot_caller
        self._cfg = cfg

    def _get_cfg(self) -> dict[str, Any]:
        return self._cfg if isinstance(self._cfg, dict) else load_config()

    def _call_routerai_direct(
        self,
        slot: str,
        messages: list[dict[str, str]],
        max_tokens: int,
        temperature: float,
    ) -> tuple[str, str]:
        cfg = self._get_cfg()
        api_key = get_api_key("routerai", cfg=cfg) or get_api_key("openrouter", cfg=cfg)
        if not api_key:
            raise LookupError("routerai_key_missing")

        resolver = get_model_resolver()
        model_id = resolver.get_model(slot) or DEFAULT_SLOT_MODELS.get(slot, DEFAULT_SLOT_MODELS["kasumi"])
        client = OpenAI(
            base_url="https://routerai.ru/api/v1",
            api_key=api_key,
            timeout=self.timeout_sec,
            max_retries=0,
        )
        response = client.chat.completions.create(
            model=model_id,
            messages=messages,
            temperature=float(temperature),
            max_tokens=int(max_tokens),
        )
        try:
            get_usage_tracker().record_from_response_payload(
                response,
                source="project_brief",
                slot=slot,
                model_slug=model_id,
            )
        except Exception as exc:
            logger.debug("Brief usage tracking skipped (%s): %s", slot, exc)

        choice = response.choices[0] if getattr(response, "choices", None) else None
        if not choice:
            raise ValueError("empty_response")
        raw_text = choice.message.content
        if not raw_text:
            raw_text = getattr(choice.message, "reasoning", "")
        return str(raw_text or "").strip(), model_id

    def _call_kaiho_direct(
        self,
        messages: list[dict[str, str]],
        max_tokens: int,
        temperature: float,
    ) -> tuple[str, str]:
        return self._call_routerai_direct("kaiho", messages, max_tokens, temperature)

    def _call_gigachat_fallback(self, messages: list[dict[str, str]]) -> tuple[str, str]:
        cfg = self._get_cfg()
        giga_key = get_api_key("gigachat", cfg=cfg)
        if not giga_key:
            raise LookupError("gigachat_key_missing")
        from gigachat import GigaChat

        client = GigaChat(credentials=giga_key, verify_ssl_certs=False, scope="GIGACHAT_API_PERS")
        response = client.chat({"model": "GigaChat", "messages": messages})
        text = str(response.choices[0].message.content or "").strip()
        return text, "GigaChat"

    def _invoke_slot(
        self,
        slot: str,
        messages: list[dict[str, str]],
        max_tokens: int,
        temperature: float,
    ) -> tuple[str, str]:
        if self._slot_caller is not None:
            return self._slot_caller(slot, messages, max_tokens, temperature)
        if slot == "uchuu":
            return self._call_routerai_direct("uchuu", messages, max_tokens, temperature)
        if slot == "kaiho":
            return self._call_kaiho_direct(messages, max_tokens, temperature)
        try:
            return self._call_routerai_direct("kasumi", messages, max_tokens, temperature)
        except Exception as rai_exc:
            cfg = self._get_cfg()
            if get_api_key("gigachat", cfg=cfg):
                logger.info("Brief kasumi RouterAI unavailable (%s), trying GigaChat", sanitize_log_text(rai_exc))
                return self._call_gigachat_fallback(messages)
            raise

    @staticmethod
    def _classify_slot_error(slot: str, exc: Exception) -> str:
        if isinstance(exc, LookupError):
            return f"{slot}_unavailable"
        if is_brief_quota_or_balance_error(exc):
            return f"{slot}_balance_or_quota"
        return f"{slot}_error"

    def generate(
        self,
        idea: str,
        notes: str = "",
        target_os: str = "",
        max_tokens: int | None = None,
    ) -> BriefGenerationResult:
        eff_max_tokens = max(400, int(max_tokens or self.max_tokens))
        os_hint = target_os or ("Windows" if sys.platform == "win32" else "Linux")
        messages = build_brief_messages(idea=idea, notes=notes, target_os=os_hint)
        reasons: list[str] = []

        for slot in self.CASCADE_ORDER:
            try:
                text, used_model = self._invoke_slot(slot, messages, eff_max_tokens, self.temperature)
            except Exception as exc:
                reason = self._classify_slot_error(slot, exc)
                reasons.append(reason)
                logger.warning(
                    "Project brief slot=%s failed (%s): %s",
                    slot,
                    reason,
                    sanitize_log_text(exc),
                )
                continue

            if is_brief_refusal(text):
                reason = f"{slot}_refusal"
                reasons.append(reason)
                logger.warning("Project brief slot=%s returned refusal/empty, advancing cascade", slot)
                continue

            fallback_reason = "; ".join(reasons)
            model_label = f"{slot}:{used_model}" if used_model and not str(used_model).startswith(f"{slot}:") else (used_model or slot)
            logger.info(
                "Project brief generated model_used=%s fallback_reason=%s",
                model_label,
                fallback_reason or "none",
            )
            return BriefGenerationResult(
                markdown=text.strip() + "\n",
                model_used=model_label,
                slot_used=slot,
                fallback_reason=fallback_reason,
                summary_lines=extract_summary_lines(text, max_lines=4),
            )

        fallback_reason = "; ".join(reasons) if reasons else "all_slots_unavailable"
        logger.warning("All brief slots failed (%s), using offline TASK.md template", fallback_reason)
        offline_md = _build_offline_template_brief(idea=idea, notes=notes, target_os=os_hint)
        return BriefGenerationResult(
            markdown=offline_md,
            model_used="offline_template",
            slot_used="offline",
            fallback_reason=fallback_reason,
            summary_lines=extract_summary_lines(offline_md, max_lines=4),
        )
