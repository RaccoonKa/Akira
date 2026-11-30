import json
import os
import re
import threading

from core.utils.config import get_user_data_path

MEMORY_VERSION = 2

MEMORY_CATEGORIES = (
    "identity",
    "tech_and_projects",
    "preferences_and_style",
    "goals_and_context",
    "relationship_with_akira",
)

CATEGORY_TITLES = {
    "identity": "Личность и база",
    "tech_and_projects": "Технологии, железо и проекты",
    "preferences_and_style": "Вкусы, привычки и стиль",
    "goals_and_context": "Цели и контекст",
    "relationship_with_akira": "Отношения с Акирой",
}

MAX_ITEMS_PER_CATEGORY = 12
MAX_TOTAL_ITEMS = 50


def _empty_categories() -> dict[str, list[str]]:
    return {cat: [] for cat in MEMORY_CATEGORIES}


def _normalize_item(text: str) -> str:
    cleaned = str(text or "").strip().strip(" .\"'«»*-•")
    if not cleaned:
        return ""
    return cleaned[0].upper() + cleaned[1:]


def _classify_fact_category(text: str) -> str:
    low = str(text or "").lower()
    if any(kw in low for kw in ("акир", "аки", "ассистент", "создател", "свят")):
        return "relationship_with_akira"
    if any(kw in low for kw in (
        "python", "c#", "c++", "js", "ts", "linux", "windows", "mint",
        "проект", "код", "гит", "github", "видеокарт", "gpu", "cpu", "сервер", "vps",
    )):
        return "tech_and_projects"
    if any(kw in low for kw in ("зовут", "имя", "город", "живёт", "лет", "учит", "работает", "професс")):
        return "identity"
    if any(kw in low for kw in ("любит", "нравится", "музык", "игр", "предпочит", "кофе", "стиль", "привыч")):
        return "preferences_and_style"
    return "goals_and_context"


def _extract_json_object(raw_text: str) -> dict | None:
    text = str(raw_text or "").strip()
    if not text:
        return None
    text = re.sub(r"```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = text.replace("```", "").strip()
    match = re.search(r"\{[\s\S]*\}", text)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _notify_telegram_memory_sync():
    try:
        from services.telegram.telegram_bot import push_context_snapshot_to_server
        push_context_snapshot_to_server()
    except Exception:
        pass


class MemoryManager:
    def __init__(self):
        self.memory_dir = get_user_data_path("memory")
        self.memory_file = os.path.join(self.memory_dir, "user_memory.json")
        self.lock = threading.RLock()
        self._portrait_summary = ""
        self._categories: dict[str, list[str]] = _empty_categories()
        self._migrate_old_files()
        self._load_portrait()

    def _migrate_old_files(self):
        old_candidates = [
            get_user_data_path("user_memory.json"),
            get_user_data_path("configs", "user_memory.json"),
        ]
        os.makedirs(self.memory_dir, exist_ok=True)

        for old_path in old_candidates:
            if os.path.exists(old_path) and os.path.abspath(old_path) != os.path.abspath(self.memory_file):
                try:
                    with open(old_path, "r", encoding="utf-8") as f:
                        old_data = json.load(f)
                    if not os.path.exists(self.memory_file):
                        with open(self.memory_file, "w", encoding="utf-8") as cur_f:
                            json.dump(old_data, cur_f, ensure_ascii=False, indent=4)
                    os.remove(old_path)
                except Exception as e:
                    print(f"[Memory Migration Warning]: {e}")

    def _build_fallback_summary_unlocked(self) -> str:
        items = self._flatten_items_unlocked()
        if not items:
            return ""
        joined = ". ".join(items[:6])
        if len(joined) > 600:
            joined = joined[:597].rsplit(" ", 1)[0] + "..."
        return joined + ("." if not joined.endswith((".", "!", "?", "...")) else "")

    def _flatten_items_unlocked(self) -> list[str]:
        all_items: list[str] = []
        for cat in MEMORY_CATEGORIES:
            all_items.extend(self._categories.get(cat, []))
        return all_items

    def _enforce_limits_unlocked(self):
        for cat in MEMORY_CATEGORIES:
            items = self._categories.get(cat, [])
            if len(items) > MAX_ITEMS_PER_CATEGORY:
                self._categories[cat] = items[-MAX_ITEMS_PER_CATEGORY:]

        total = sum(len(self._categories[c]) for c in MEMORY_CATEGORIES)
        while total > MAX_TOTAL_ITEMS:
            longest_cat = max(MEMORY_CATEGORIES, key=lambda c: len(self._categories[c]))
            if not self._categories[longest_cat]:
                break
            self._categories[longest_cat].pop(0)
            total -= 1

    def _load_portrait(self):
        with self.lock:
            categories = _empty_categories()
            summary = ""
            needs_migration_save = False

            if os.path.exists(self.memory_file):
                try:
                    with open(self.memory_file, "r", encoding="utf-8") as f:
                        data = json.load(f)

                    if isinstance(data, dict) and isinstance(data.get("categories"), dict):
                        raw_cats = data["categories"]
                        for cat in MEMORY_CATEGORIES:
                            raw_list = raw_cats.get(cat, [])
                            if isinstance(raw_list, list):
                                seen = {x.lower() for cats in categories.values() for x in cats}
                                for raw_item in raw_list:
                                    norm = _normalize_item(raw_item)
                                    if norm and norm.lower() not in seen:
                                        categories[cat].append(norm)
                                        seen.add(norm.lower())
                        summary = str(data.get("portrait_summary") or "").strip()
                        if data.get("version") != MEMORY_VERSION:
                            needs_migration_save = True
                    else:
                        raw_facts = data if isinstance(data, list) else (data.get("facts", []) if isinstance(data, dict) else [])
                        seen_low: set[str] = set()
                        for raw_item in raw_facts:
                            norm = _normalize_item(raw_item)
                            if norm and norm.lower() not in seen_low:
                                cat = _classify_fact_category(norm)
                                categories[cat].append(norm)
                                seen_low.add(norm.lower())
                        needs_migration_save = True
                except Exception as e:
                    print(f"[Memory Load Error]: {e}")

            self._categories = categories
            self._enforce_limits_unlocked()
            self._portrait_summary = summary or self._build_fallback_summary_unlocked()

            if needs_migration_save:
                self._save_portrait_unlocked()

    def _save_portrait_unlocked(self):
        os.makedirs(self.memory_dir, exist_ok=True)
        payload = {
            "version": MEMORY_VERSION,
            "portrait_summary": self._portrait_summary,
            "categories": {cat: list(self._categories.get(cat, [])) for cat in MEMORY_CATEGORIES},
        }
        try:
            with open(self.memory_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=4)
        except Exception as e:
            print(f"[Memory Save Error]: {e}")

    def reload(self):
        self._load_portrait()

    @property
    def facts(self) -> list[str]:
        with self.lock:
            return self._flatten_items_unlocked()

    @facts.setter
    def facts(self, values: list[str]):
        with self.lock:
            self._categories = _empty_categories()
            seen: set[str] = set()
            for raw_item in (values or []):
                norm = _normalize_item(raw_item)
                if norm and norm.lower() not in seen:
                    self._categories[_classify_fact_category(norm)].append(norm)
                    seen.add(norm.lower())
            self._enforce_limits_unlocked()
            self._portrait_summary = self._build_fallback_summary_unlocked()

    def get_portrait_snapshot(self) -> dict:
        with self.lock:
            return {
                "version": MEMORY_VERSION,
                "portrait_summary": self._portrait_summary,
                "categories": {cat: list(self._categories.get(cat, [])) for cat in MEMORY_CATEGORIES},
            }

    def _remove_item_unlocked(self, target_text: str) -> bool:
        target_low = str(target_text or "").strip().strip(" .\"'«»*-•").lower()
        if not target_low:
            return False
        removed = False
        for cat in MEMORY_CATEGORIES:
            current = self._categories.get(cat, [])
            filtered = [item for item in current if item.strip().strip(" .\"'«»*-•").lower() != target_low]
            if len(filtered) != len(current):
                self._categories[cat] = filtered
                removed = True
        return removed

    def _item_exists_unlocked(self, item_text: str) -> bool:
        target_low = item_text.strip().lower()
        for cat in MEMORY_CATEGORIES:
            if any(existing.strip().lower() == target_low for existing in self._categories.get(cat, [])):
                return True
        return False

    def add_fact(self, fact: str, category: str | None = None, push_sync: bool = True):
        norm = _normalize_item(fact)
        if not norm:
            return
        target_cat = category if category in MEMORY_CATEGORIES else _classify_fact_category(norm)

        changed = False
        with self.lock:
            if not self._item_exists_unlocked(norm):
                self._categories[target_cat].append(norm)
                self._enforce_limits_unlocked()
                if not self._portrait_summary:
                    self._portrait_summary = self._build_fallback_summary_unlocked()
                self._save_portrait_unlocked()
                changed = True

        if changed and push_sync:
            _notify_telegram_memory_sync()

    def remove_item(self, item_text: str, category: str | None = None, push_sync: bool = True) -> bool:
        removed = False
        with self.lock:
            if category and category in MEMORY_CATEGORIES:
                target_low = str(item_text or "").strip().strip(" .\"'«»*-•").lower()
                before = len(self._categories[category])
                self._categories[category] = [
                    x for x in self._categories[category]
                    if x.strip().strip(" .\"'«»*-•").lower() != target_low
                ]
                removed = len(self._categories[category]) != before
            if not removed:
                removed = self._remove_item_unlocked(item_text)
            if removed:
                self._portrait_summary = self._build_fallback_summary_unlocked()
                self._save_portrait_unlocked()

        if removed and push_sync:
            _notify_telegram_memory_sync()
        return removed

    def clear_memory(self):
        with self.lock:
            self._categories = _empty_categories()
            self._portrait_summary = ""
            self._save_portrait_unlocked()
        _notify_telegram_memory_sync()

    def _apply_portrait_action(self, parsed: dict) -> bool:
        if not isinstance(parsed, dict):
            return False

        action = str(parsed.get("action") or "NONE").strip().upper()
        if action not in ("ADD", "UPDATE", "REMOVE"):
            return False

        raw_cat = str(parsed.get("category") or "").strip().lower()
        old_item = str(parsed.get("old_item") or "").strip()
        new_item = _normalize_item(parsed.get("new_item") or "")
        new_summary = str(parsed.get("portrait_summary") or "").strip()

        changed = False
        with self.lock:
            if action == "REMOVE":
                target_old = old_item or new_item
                if target_old:
                    changed = self._remove_item_unlocked(target_old)
            elif action == "UPDATE":
                if not new_item or len(new_item) > 180:
                    return False
                if old_item:
                    self._remove_item_unlocked(old_item)
                cat = raw_cat if raw_cat in MEMORY_CATEGORIES else _classify_fact_category(new_item)
                if not self._item_exists_unlocked(new_item):
                    self._categories[cat].append(new_item)
                    changed = True
            elif action == "ADD":
                if not new_item or len(new_item) > 180:
                    return False
                cat = raw_cat if raw_cat in MEMORY_CATEGORIES else _classify_fact_category(new_item)
                if not self._item_exists_unlocked(new_item):
                    self._categories[cat].append(new_item)
                    changed = True

            if changed:
                self._enforce_limits_unlocked()
                if new_summary:
                    self._portrait_summary = new_summary[:800]
                elif not self._portrait_summary or action == "REMOVE":
                    self._portrait_summary = self._build_fallback_summary_unlocked()
                self._save_portrait_unlocked()

        if changed:
            _notify_telegram_memory_sync()
        return changed

    def get_memory_context(self) -> str:
        with self.lock:
            has_items = any(self._categories[cat] for cat in MEMORY_CATEGORIES)
            if not has_items and not self._portrait_summary:
                return ""

            sections: list[str] = ["\n\nДОСЬЕ И ПОРТРЕТ ПОЛЬЗОВАТЕЛЯ (ДОЛГОВРЕМЕННАЯ ПАМЯТЬ):"]
            if self._portrait_summary:
                sections.append(f"ПОРТРЕТ ПОЛЬЗОВАТЕЛЯ (РЕЗЮМЕ):\n{self._portrait_summary}")

            for cat in MEMORY_CATEGORIES:
                items = self._categories.get(cat, [])
                if items:
                    title = CATEGORY_TITLES.get(cat, cat)
                    bullets = "\n".join(f"- {item}" for item in items)
                    sections.append(f"[{title}]:\n{bullets}")

            sections.append("Используй эти знания естественным образом в общении, если это уместно.")
            return "\n\n".join(sections)

    def get_memory_summary(self, max_chars: int = 2000) -> str:
        with self.lock:
            blocks: list[str] = []
            if self._portrait_summary:
                blocks.append(f"Резюме: {self._portrait_summary}")

            for cat in MEMORY_CATEGORIES:
                items = self._categories.get(cat, [])
                if items:
                    title = CATEGORY_TITLES.get(cat, cat)
                    joined_items = "; ".join(items)
                    blocks.append(f"{title}: {joined_items}")

            if not blocks:
                return ""

            result = ""
            for block in blocks:
                candidate = f"{result}\n{block}" if result else block
                if len(candidate) > max_chars:
                    remaining = max_chars - len(result) - (1 if result else 0)
                    if remaining > 20:
                        part = block[: remaining - 3].rstrip() + "..."
                        result = f"{result}\n{part}" if result else part
                    elif not result:
                        result = block[:max_chars]
                    break
                result = candidate
            return result

    def extract_facts_async(self, client, model_name: str, user_text: str, assistant_reply: str):
        threading.Thread(
            target=self._extract_worker,
            args=(client, model_name, user_text, assistant_reply),
            daemon=True,
        ).start()

    def _extract_worker(self, client, model_name: str, user_text: str, assistant_reply: str):
        if not client or len(str(user_text or "").strip()) < 6:
            return

        ignore_prefixes = (
            "включи", "выключи", "поставь", "пауза", "громкость",
            "погода", "запусти", "открой", "найди", "сколько время", "покажи",
        )
        low_text = user_text.lower().strip()
        if low_text.startswith(ignore_prefixes) and "запомни" not in low_text:
            return

        current_portrait_json = json.dumps(self.get_portrait_snapshot(), ensure_ascii=False)
        extraction_prompt = (
            "Ты — аналитик долговременной памяти Акиры. В диалоге участвуют Пользователь и Ассистент (Акира / Аки).\n"
            "Проанализируй текущий портрет пользователя и последнюю пару реплик.\n"
            "Если пользователь не сообщил значимых личных сведений или просто болтает/спрашивает общую тему — верни action: NONE.\n"
            "Если факт новый — верни ADD. Если факт обновляет/меняет существующий (например смену ОС, модели, статуса) — верни UPDATE и укажи ТОЧНЫЙ old_item из текущего портрета. Если пользователь просит забыть пункт — верни REMOVE.\n\n"
            "ПРАВИЛА:\n"
            "1. Категории: identity, tech_and_projects, preferences_and_style, goals_and_context, relationship_with_akira.\n"
            "2. ОТНОШЕНИЕ К АКИРЕ: Акира (Аки) — сам ассистент, а НЕ сторонняя персона. "
            "Если пользователь тепло обращается к Акире ('любимая', 'моя хорошая', 'я тебя люблю') — пиши в relationship_with_akira (например: 'Пользователь тепло любит Акиру и считает её своей любимой').\n"
            "3. Формулируй new_item кратко от 3-го лица без воды.\n"
            "4. Если action != NONE, верни обновлённый связный portrait_summary в 3–5 предложениях от 3-го лица.\n"
            "5. ОТВЕТЬ СТРОГО В JSON БЕЗ ЛИШНЕГО ТЕКСТА:\n"
            '{"action": "ADD|UPDATE|REMOVE|NONE", "category": "...", "old_item": "...", "new_item": "...", "portrait_summary": "..."}\n\n'
            f"Текущий портрет:\n{current_portrait_json}\n\n"
            f"Реплика пользователя: {user_text}\n"
            f"Ответ ассистента: {assistant_reply}\n"
        )

        try:
            raw_content = ""

            if hasattr(client, "chat") and callable(client.chat):
                res = client.chat({
                    "model": model_name if model_name else "GigaChat",
                    "messages": [{"role": "user", "content": extraction_prompt}],
                })
                if res and getattr(res, "choices", None):
                    raw_content = getattr(res.choices[0].message, "content", "")

            elif hasattr(client, "chat") and hasattr(client.chat, "completions"):
                if "/" in model_name or ":" in model_name:
                    target_model = model_name
                else:
                    from services.model_resolver import get_model_resolver
                    target_model = get_model_resolver().get_model("kasumi")
                response = client.chat.completions.create(
                    model=target_model,
                    messages=[{"role": "user", "content": extraction_prompt}],
                    temperature=0.2,
                    max_tokens=320,
                )
                if response and getattr(response, "choices", None):
                    choice = response.choices[0]
                    raw_content = getattr(choice.message, "content", None)
                    if not raw_content:
                        raw_content = getattr(choice.message, "reasoning", "")

            parsed = _extract_json_object(str(raw_content or ""))
            if parsed:
                self._apply_portrait_action(parsed)
        except Exception as e:
            print(f"[Memory Extract Error]: {e}")
