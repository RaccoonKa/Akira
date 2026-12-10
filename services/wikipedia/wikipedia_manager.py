import re
import requests
from core.logger import get_logger

logger = get_logger("wikipedia_manager")


class WikipediaManager:
    def __init__(self, lang="ru"):
        self.lang = lang
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "AkiraVoiceAssistant/6.0.0 (https://github.com; contact@akira.local)"
        })
        self.api_url = f"https://{self.lang}.wikipedia.org/w/api.php"

    def _clean_text(self, text):
        if not text:
            return ""

        text = re.sub(r'\([^)]*\)', '', text)
        text = re.sub(r'\[[^\]]*\]', '', text)
        text = re.sub(r'\s+', ' ', text)
        text = re.sub(r'\s+([.,!?;:])', r'\1', text)
        return text.strip()

    def search(self, query):
        if not query:
            return None

        clean_query = re.sub(r'[^\w\s]', '', query).strip()
        if not clean_query:
            return None

        params = {
            "action": "query",
            "format": "json",
            "prop": "extracts",
            "exintro": 1,
            "explaintext": 1,
            "redirects": 1,
            "generator": "search",
            "gsrsearch": clean_query,
            "gsrlimit": 1
        }

        try:
            resp = self.session.get(self.api_url, params=params, timeout=2.0)
            if resp.status_code == 200:
                data = resp.json()
                pages = data.get("query", {}).get("pages", {})
                if pages:
                    page = list(pages.values())[0]
                    extract = page.get("extract", "")
                    clean_extract = self._clean_text(extract)
                    if clean_extract:
                        sentences = re.split(r'(?<=[.!?])\s+', clean_extract)
                        result = " ".join(sentences[:2])
                        if len(result) > 15:
                            return result
        except Exception as e:
            logger.warning("[Wikipedia Error]: %s", e)

        return None

    def fetch_article_full(self, title_query: str, timeout: float = 3.0) -> tuple[str, str] | None:
        clean_q = str(title_query or "").strip()
        if not clean_q:
            return None
        params = {
            "action": "query",
            "format": "json",
            "prop": "extracts",
            "explaintext": 1,
            "redirects": 1,
            "titles": clean_q,
        }
        try:
            resp = self.session.get(self.api_url, params=params, timeout=float(timeout))
            if resp.status_code == 200:
                data = resp.json()
                pages = data.get("query", {}).get("pages", {})
                if pages:
                    for page_id, page in pages.items():
                        if str(page_id) == "-1" or page.get("missing") is not None:
                            continue
                        extract = str(page.get("extract") or "").strip()
                        title = str(page.get("title") or clean_q).strip()
                        if extract:
                            return title, extract
        except Exception as e:
            logger.debug("[Wikipedia Full Fetch Error] (%s): %s", clean_q, e)

        search_params = {
            "action": "query",
            "format": "json",
            "prop": "extracts",
            "explaintext": 1,
            "redirects": 1,
            "generator": "search",
            "gsrsearch": clean_q,
            "gsrlimit": 1,
        }
        try:
            resp = self.session.get(self.api_url, params=search_params, timeout=float(timeout))
            if resp.status_code == 200:
                data = resp.json()
                pages = data.get("query", {}).get("pages", {})
                if pages:
                    page = list(pages.values())[0]
                    extract = str(page.get("extract") or "").strip()
                    title = str(page.get("title") or clean_q).strip()
                    if extract:
                        return title, extract
        except Exception as e:
            logger.debug("[Wikipedia Full Search Error] (%s): %s", clean_q, e)
        return None