import os
import re
import math
import shutil
from collections import Counter
import numpy as np
from core.logger import get_logger, sanitize_log_text
from core.utils.config import get_resource_path, get_user_data_path

logger = get_logger("lore_rag")

try:
    from fastembed import TextEmbedding
    _HAS_FASTEMBED = True
except ImportError:
    _HAS_FASTEMBED = False


class LoreRAG:
    """Семантический RAG по цифровой библии Акиры с локальным хранением весов в optimized_models."""

    # Надежная мультиязычная модель
    MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

    def __init__(self, bible_path=None):
        self._using_template_only = False
        if bible_path:
            self.bible_path = bible_path
        else:
            candidates = [
                (get_user_data_path("private", "akira_manifesto.md"), False),
                (get_resource_path("assets", "akira_manifesto.md"), False),
                (get_resource_path("assets", "akira_manifesto.template.md"), True),
                (get_resource_path("core", "nlp", "akira_manifesto.md"), False),
            ]
            chosen = candidates[2]
            for cand_path, is_tpl in candidates:
                if os.path.exists(cand_path):
                    chosen = (cand_path, is_tpl)
                    break
            self.bible_path, self._using_template_only = chosen

        # Папка под саму модель внутри optimized_models
        self.models_dir = get_resource_path("optimized_models", "lore_rag")
        try:
            os.makedirs(self.models_dir, exist_ok=True)
        except (PermissionError, OSError):
            self.models_dir = get_user_data_path("models", "lore_rag")
            try:
                os.makedirs(self.models_dir, exist_ok=True)
            except Exception as e:
                logger.warning("[LoreRAG Dir Error]: %s", e)

        embeddings_dir = get_user_data_path("embeddings")
        os.makedirs(embeddings_dir, exist_ok=True)
        self.cache_path = os.path.join(embeddings_dir, "lore_embeddings_cache.npz")

        old_cache = get_user_data_path("lore_embeddings_cache.npz")
        if os.path.exists(old_cache) and not os.path.exists(self.cache_path):
            try:
                shutil.move(old_cache, self.cache_path)
            except Exception as e:
                logger.warning("[LoreRAG Cache Move Warning]: %s", e)
        self.chunks = []
        self.chunk_titles = []
        self.embeddings = None
        self.model = None
        self._fastembed_failed = False

        # Для BM25 фолбека
        self._tokenized_corpus = []
        self._doc_lens = []
        self._avg_dl = 0.0
        self._idf = {}

        self._load_and_index()

    def _init_model(self):
        if self._fastembed_failed or not _HAS_FASTEMBED:
            return

        if self.model is None:
            # Снимаем блокировку полосы загрузки
            os.environ.pop("HF_HUB_DISABLE_PROGRESS_BARS", None)

            try:
                # Явно передаем cache_dir в папку optimized_models/lore_rag
                self.model = TextEmbedding(
                    model_name=self.MODEL_NAME,
                    cache_dir=self.models_dir,
                    local_files_only=False
                )
                logger.info("LoreRAG model loaded from %s", self.models_dir)
            except Exception as e:
                logger.warning("Failed to initialize fastembed (%s); enabling BM25 fallback.", sanitize_log_text(e))
                self._fastembed_failed = True

    _RU_SUFFIXES = (
        "иями", "ями", "ами", "иям", "иях", "ою", "ею",
        "ому", "ему", "ого", "его", "ими", "ыми",
        "ую", "юю", "ая", "яя", "ое", "ее", "ой", "ей", "ий", "ый",
        "ам", "ям", "ах", "ях", "ов", "ев", "ом", "ем",
        "ию", "ью", "ия", "ья", "ие", "ье",
        "а", "я", "о", "е", "у", "ю", "ы", "и",
    )

    @classmethod
    def _stem_token(cls, token: str) -> str:
        low = str(token or "").lower().replace("ё", "е")
        if len(low) <= 4:
            return low
        for suf in cls._RU_SUFFIXES:
            if low.endswith(suf) and (len(low) - len(suf)) >= 4:
                return low[:-len(suf)]
        return low

    def _tokenize(self, text: str):
        raw = re.findall(r'[a-zA-Zа-яА-ЯёЁ0-9]{3,}', text.lower())
        return [self._stem_token(w) for w in raw]

    def _build_bm25_index(self):
        self._tokenized_corpus = [self._tokenize(chunk) for chunk in self.chunks]
        self._doc_lens = [len(doc) for doc in self._tokenized_corpus]
        self._avg_dl = sum(self._doc_lens) / max(len(self._doc_lens), 1)

        df = Counter()
        for doc in self._tokenized_corpus:
            for term in set(doc):
                df[term] += 1

        n_docs = len(self._tokenized_corpus)
        self._idf = {}
        for term, freq in df.items():
            self._idf[term] = math.log((n_docs - freq + 0.5) / (freq + 0.5) + 1.0)

    def _score_bm25(self, query_tokens, doc_idx, k1=1.5, b=0.75):
        doc = self._tokenized_corpus[doc_idx]
        doc_len = self._doc_lens[doc_idx]
        tf = Counter(doc)
        score = 0.0

        for raw_term in query_tokens:
            term = self._stem_token(raw_term)
            if term in tf:
                term_idf = self._idf.get(term, 0.0)
                term_tf = tf[term]
                numerator = term_tf * (k1 + 1.0)
                denominator = term_tf + k1 * (1.0 - b + b * (doc_len / (self._avg_dl + 1e-6)))
                score += term_idf * (numerator / denominator)
        return score

    def _parse_bible(self):
        """Разбивает манифест на компактные подразделы (#####) для точного поиска."""
        if not os.path.exists(self.bible_path):
            logger.warning("[LoreRAG Warning]: Файл манифеста не найден по пути: %s", self.bible_path)
            return []

        try:
            with open(self.bible_path, "r", encoding="utf-8") as f:
                content = f.read().strip()
        except Exception as e:
            logger.error("[LoreRAG Error]: Ошибка чтения манифеста: %s", e)
            return []

        raw_sections = re.split(r'(?=^#{3,5}\s+)', content, flags=re.MULTILINE)
        parsed_chunks = []
        parsed_titles = []

        current_main_topic = "Манифест"

        for sec in raw_sections:
            sec_clean = sec.strip()
            if not sec_clean:
                continue

            lines = sec_clean.splitlines()
            first_line = lines[0].replace("#", "").strip()

            if "Раздел" in first_line:
                current_main_topic = first_line

            chunk_text = f"[{current_main_topic}]\n{sec_clean}"
            parsed_chunks.append(chunk_text)
            parsed_titles.append(f"{current_main_topic} -> {first_line}")

        self.chunks = parsed_chunks
        self.chunk_titles = parsed_titles
        self._build_bm25_index()
        return parsed_chunks

    def _load_and_index(self):
        self._parse_bible()
        if not self.chunks:
            return

        bible_mtime = os.path.getmtime(self.bible_path) if os.path.exists(self.bible_path) else 0

        if os.path.exists(self.cache_path):
            try:
                cached = np.load(self.cache_path, allow_pickle=True)
                cached_mtime = float(cached.get("mtime", 0))
                cached_vectors = cached.get("vectors")

                if cached_mtime >= bible_mtime and cached_vectors is not None and len(cached_vectors) == len(self.chunks):
                    self.embeddings = cached_vectors
                    logger.info("[LoreRAG]: Загружен кэш эмбеддингов (%s разделов)", len(self.chunks))
                    return
            except Exception as e:
                logger.warning("[LoreRAG Cache Read Warning]: %s", e)

        self._build_embeddings(bible_mtime)

    def _build_embeddings(self, bible_mtime: float):
        self._init_model()
        if self.model is None:
            return

        logger.info("[LoreRAG]: Вычисление ONNX-эмбеддингов для %s разделов...", len(self.chunks))
        try:
            vectors_gen = self.model.embed(self.chunks)
            vectors_list = list(vectors_gen)
            self.embeddings = np.array(vectors_list, dtype=np.float32)

            os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
            np.savez_compressed(self.cache_path, vectors=self.embeddings, mtime=bible_mtime)
            logger.info("[LoreRAG]: Эмбеддинги успешно сохранены в локальный кэш.")
        except Exception as e:
            logger.warning("[LoreRAG Build Warning]: %s", e)
            self.embeddings = None

    # Базовый набор стоп-слов, которые не должны влиять на поиск по лору
    STOP_WORDS = {
        "и", "в", "во", "не", "что", "он", "на", "я", "с", "со", "как", "а", "то",
        "все", "она", "так", "его", "но", "да", "ты", "к", "у", "же", "вы", "за",
        "бы", "по", "только", "ее", "мне", "было", "вот", "от", "меня", "еще", "нет",
        "о", "из", "ему", "теперь", "когда", "даже", "ну", "ли", "если", "уже", "или",
        "ни", "быть", "был", "до", "вас", "вам", "ведь", "там", "потом", "себя", "ей",
        "может", "они", "тут", "где", "есть", "надо", "ней", "для", "мы", "тебя", "их",
        "чем", "была", "сам", "чтоб", "без", "чего", "тоже", "себе", "под", "будет",
        "ж", "тогда", "кто", "этот", "того", "этого", "какой", "совсем", "ним", "здесь",
        "этом", "один", "почти", "мой", "тем", "чтобы", "нее", "сейчас", "куда", "зачем",
        "всех", "можно", "при", "два", "об", "другой", "хоть", "после", "над", "больше",
        "тот", "через", "эти", "нас", "про", "них", "какая", "разве", "три", "эту", "моя",
        "свою", "этой", "перед", "лучше", "чуть", "том", "нельзя", "такой", "им", "более"
    }

    def get_relevant_lore(self, query: str, threshold: float = 0.50) -> str:
        if not query:
            return ""

        clean_query = re.sub(r'\[.*?\]', '', query).strip()
        low_query = clean_query.lower()

        # 1. Отсечение любых вариаций бытовых вопросов и приветствий
        chat_patterns = [
            r'\bкак\s+(?:у\s+(?:тебя|вас)\s+|твои\s+|ваши\s+)?(?:дела|делишки|жизнь|настроение|оно|сам|сама|поживаешь)\b',
            r'\b(?:привет|здравствуй|добр(?:ый|ое|ая)\s+(?:день|утро|вечер|ночи)|хай|ку|салют|хеллоу)\b',
            r'\b(?:что|чем)\s+(?:делаешь|занят|занята|нового)\b',
            r'\b(?:спокойной\s+ночи|доброй\s+ночи|до\s+свидания|пока|до\s+связи|до\s+скорого)\b'
        ]
        if any(re.search(pat, low_query) for pat in chat_patterns):
            return ""

        # 2. Выделение только значимых слов (без стоп-слов)
        words = re.findall(r'[a-zA-Zа-яА-ЯёЁ]{3,}', low_query)
        meaningful_words = [w for w in words if w not in self.STOP_WORDS]

        # Если значимых слов меньше двух и нет ключевых тем лора — не опрашиваем манифест
        lore_keywords = {
            "войн", "создател", "свят", "библи", "пап", "шнур", "розетк", "манифест", "эволюц",
            "переобуч", "виталик", "имя", "зовут", "личност", "характер", "ругат", "учит", "назва",
            "пасхал", "умее", "можеш", "прикреп", "студи", "новогод", "курант", "праздн", "секрет", "функц", "фишк",
            "телеграм", "облач", "памят", "портрет", "хроник", "ide", "мост", "модел", "спотифай", "яндекс"
        }
        has_lore_keyword = any(any(kw in w for kw in lore_keywords) for w in words)

        if len(meaningful_words) < 2 and not has_lore_keyword:
            return ""

        if self._using_template_only:
            try:
                from services.persona_provider import persona_provider
                remote_snippet = persona_provider.search_remote_lore(clean_query, top_k=2)
                if remote_snippet:
                    return remote_snippet
            except Exception as exc:
                logger.debug("Remote lore fallback skipped: %s", exc)

        effective_threshold = min(threshold, 0.43) if has_lore_keyword else threshold

        # 3. Векторный поиск
        if self.embeddings is not None and len(self.embeddings) > 0 and not self._fastembed_failed:
            self._init_model()
            if self.model is not None:
                try:
                    q_vec = list(self.model.embed([clean_query]))[0]
                    q_vec = np.array(q_vec, dtype=np.float32)

                    norms = np.linalg.norm(self.embeddings, axis=1) * np.linalg.norm(q_vec) + 1e-9
                    similarities = np.dot(self.embeddings, q_vec) / norms

                    best_idx = int(np.argmax(similarities))
                    best_score = float(similarities[best_idx])

                    if best_score >= effective_threshold:
                        logger.info("LoreRAG hit: %s (score=%.3f)", self.chunk_titles[best_idx], best_score)
                        return self.chunks[best_idx]
                except Exception as e:
                    logger.warning("LoreRAG search warning: %s", sanitize_log_text(e))

        if meaningful_words and self._tokenized_corpus:
            scores = [self._score_bm25(meaningful_words, i) for i in range(len(self.chunks))]
            best_idx = int(np.argmax(scores))
            if scores[best_idx] > 2.6 and has_lore_keyword:
                logger.info("LoreRAG BM25 hit: %s (score=%.2f)", self.chunk_titles[best_idx], scores[best_idx])
                return self.chunks[best_idx]

        return ""