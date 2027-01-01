import email
import importlib.util
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from email import policy

from core.logger import get_logger

logger = get_logger("document_parser")

TEXT_EXTENSIONS = frozenset({
    ".txt", ".md", ".markdown", ".rst", ".tex", ".bib", ".org", ".adoc",
    ".py", ".pyw", ".pyi", ".ipynb",
    ".cs", ".csproj", ".sln", ".vb", ".fs",
    ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts",
    ".vue", ".svelte", ".astro",
    ".html", ".htm", ".xhtml", ".css", ".scss", ".sass", ".less", ".svg",
    ".json", ".jsonl", ".ndjson", ".csv", ".tsv", ".log",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env", ".properties", ".plist",
    ".xml", ".xsd", ".xsl", ".wxs", ".manifest",
    ".sql", ".graphql", ".gql", ".proto", ".thrift",
    ".sh", ".bash", ".zsh", ".fish", ".bat", ".cmd", ".ps1", ".psm1",
    ".c", ".h", ".cpp", ".hpp", ".cc", ".cxx", ".hh", ".hxx", ".cu", ".cuh",
    ".java", ".kt", ".kts", ".scala", ".groovy", ".gradle",
    ".go", ".rs", ".swift", ".dart", ".rb", ".php", ".lua", ".r", ".pl", ".pm",
    ".ex", ".exs", ".erl", ".hs", ".clj", ".zig", ".nim", ".v", ".m", ".mm",
    ".pas", ".dpr", ".dpk", ".dfm", ".inc", ".pp", ".lpr",
    ".asm", ".s", ".glsl", ".hlsl", ".wgsl",
    ".dockerfile", ".mk", ".cmake", ".tf", ".tfvars", ".hcl", ".nix",
    ".desktop", ".service", ".socket", ".timer", ".reg", ".inf",
    ".diff", ".patch", ".gitignore", ".gitattributes", ".dockerignore", ".editorconfig",
    ".srt", ".vtt", ".ass", ".sub", ".ics", ".vcf", ".m3u", ".m3u8",
})

EXTENSIONLESS_TEXT_NAMES = frozenset({
    "dockerfile", "makefile", "procfile", "justfile", "vagrantfile",
    "jenkinsfile", "license", "readme", "changelog", "authors",
    ".env", ".gitignore", ".gitattributes", ".dockerignore", ".editorconfig",
    ".bashrc", ".zshrc", ".profile",
})

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tiff", ".tif", ".gif"})
OFFICE_DOC_EXTENSIONS = frozenset({".pdf", ".docx", ".doc", ".xlsx", ".xlsm", ".pptx", ".odt", ".ods", ".odp", ".rtf"})
EBOOK_MAIL_ARCHIVE_EXTENSIONS = frozenset({".fb2", ".epub", ".eml", ".zip"})

SUPPORTED_EXTENSIONS = (
    TEXT_EXTENSIONS
    | IMAGE_EXTENSIONS
    | OFFICE_DOC_EXTENSIONS
    | EBOOK_MAIL_ARCHIVE_EXTENSIONS
)


def build_supported_file_dialog_filter(include_images_group: bool = True) -> str:
    all_globs = " ".join(f"*{ext}" for ext in sorted(SUPPORTED_EXTENSIONS))
    img_globs = " ".join(f"*{ext}" for ext in sorted(IMAGE_EXTENSIONS))
    doc_globs = " ".join(f"*{ext}" for ext in sorted(OFFICE_DOC_EXTENSIONS | EBOOK_MAIL_ARCHIVE_EXTENSIONS))
    code_globs = " ".join(f"*{ext}" for ext in sorted(TEXT_EXTENSIONS))
    parts = [f"Все поддерживаемые ({all_globs})"]
    if include_images_group:
        parts.append(f"Изображения ({img_globs})")
    parts.append(f"Документы и книги ({doc_globs})")
    parts.append(f"Текст и код ({code_globs})")
    parts.append("Все файлы (*)")
    return ";;".join(parts)


_RTF_HEX_RE = re.compile(r"\\'([0-9a-fA-F]{2})")
_RTF_UNI_RE = re.compile(r"\\u(-?\d+)\??")
_RTF_SKIP_GROUPS_RE = re.compile(r"\{\\\*(?:[^{}]|\{[^{}]*\})*\}")
_RTF_CTRL_RE = re.compile(r"\\[a-zA-Z]+-?\d* ?|[{}]")


class DocumentParser:
    def __init__(self):
        self.ocr = None

    def _init_ocr(self):
        if self.ocr is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
                self.ocr = RapidOCR()
            except ImportError:
                pass

    def parse_file(self, file_path: str) -> str:
        if not os.path.exists(file_path):
            return ""

        base_low = os.path.basename(file_path).lower()
        ext = os.path.splitext(file_path)[1].lower()

        try:
            if ext in TEXT_EXTENSIONS or (not ext and base_low in EXTENSIONLESS_TEXT_NAMES) or base_low in EXTENSIONLESS_TEXT_NAMES:
                return self._parse_txt(file_path)
            if ext == ".pdf":
                return self._parse_pdf(file_path)
            if ext in (".docx", ".doc"):
                return self._parse_docx(file_path)
            if ext in (".xlsx", ".xlsm"):
                return self._parse_xlsx(file_path)
            if ext == ".pptx":
                return self._parse_pptx(file_path)
            if ext in (".odt", ".ods", ".odp"):
                return self._parse_odf(file_path)
            if ext == ".rtf":
                return self._parse_rtf(file_path)
            if ext == ".fb2":
                return self._parse_fb2(file_path)
            if ext == ".epub":
                return self._parse_epub(file_path)
            if ext == ".eml":
                return self._parse_eml(file_path)
            if ext == ".zip":
                return self._parse_zip(file_path)
            if ext in IMAGE_EXTENSIONS:
                return self._parse_image(file_path)
            return f"Формат {ext or base_low} пока не поддерживается."
        except Exception as e:
            logger.warning("[DocumentParser Error] (%s): %s", file_path, e)
            return f"Ошибка при чтении файла: {e}"

    def _parse_txt(self, file_path: str) -> str:
        with open(file_path, "rb") as f:
            raw = f.read()
        for enc in ("utf-8-sig", "cp1251", "utf-16"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace")

    def _parse_pdf(self, file_path: str) -> str:
        if importlib.util.find_spec("pypdf") is None:
            return "Библиотека pypdf не установлена."

        from pypdf import PdfReader
        text = ""
        with open(file_path, "rb") as f:
            reader = PdfReader(f)
            for page in reader.pages:
                extracted = page.extract_text()
                if extracted:
                    text += extracted + "\n"

        if not text.strip():
            return "В этом PDF нет текстового слоя."
        return text.strip()

    def _parse_docx(self, file_path: str) -> str:
        if importlib.util.find_spec("docx") is None:
            return "Библиотека python-docx не установлена."

        import docx
        doc = docx.Document(file_path)
        parts: list[str] = []
        for p in doc.paragraphs:
            if p.text.strip():
                parts.append(p.text.strip())
        for table in doc.tables:
            rows_out: list[str] = []
            for row in table.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                if any(cells):
                    rows_out.append(" | ".join(cells))
            if rows_out:
                parts.append("\n".join(rows_out))
        return "\n".join(parts).strip()

    def _parse_xlsx(self, file_path: str) -> str:
        with zipfile.ZipFile(file_path, "r") as zf:
            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root.iter():
                    if si.tag.endswith("}si") or si.tag == "si":
                        chunks = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                        shared_strings.append("".join(chunks))

            sheet_names: list[str] = []
            if "xl/workbook.xml" in zf.namelist():
                wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                for sh in wb_root.iter():
                    if sh.tag.endswith("}sheet") or sh.tag == "sheet":
                        name = sh.attrib.get("name")
                        if name:
                            sheet_names.append(name)

            sheet_files = sorted(
                n for n in zf.namelist()
                if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
            )
            out: list[str] = []
            for idx, sfile in enumerate(sheet_files):
                title = sheet_names[idx] if idx < len(sheet_names) else f"Sheet {idx + 1}"
                s_root = ET.fromstring(zf.read(sfile))
                rows: list[str] = []
                for row in s_root.iter():
                    if not (row.tag.endswith("}row") or row.tag == "row"):
                        continue
                    vals: list[str] = []
                    for cell in row:
                        if not (cell.tag.endswith("}c") or cell.tag == "c"):
                            continue
                        ctype = cell.attrib.get("t", "")
                        val = ""
                        if ctype == "inlineStr":
                            val = "".join(t.text or "" for t in cell.iter() if t.tag.endswith("}t") or t.tag == "t")
                        else:
                            v_el = next((ch for ch in cell if ch.tag.endswith("}v") or ch.tag == "v"), None)
                            if v_el is not None and v_el.text is not None:
                                raw_v = v_el.text
                                if ctype == "s":
                                    try:
                                        val = shared_strings[int(raw_v)]
                                    except (ValueError, IndexError):
                                        val = raw_v
                                else:
                                    val = raw_v
                        vals.append(val.strip())
                    if any(vals):
                        rows.append(" | ".join(vals))
                if rows:
                    out.append(f"[Лист: {title}]\n" + "\n".join(rows))
            return "\n\n".join(out).strip() or "Таблица пуста."

    def _parse_pptx(self, file_path: str) -> str:
        with zipfile.ZipFile(file_path, "r") as zf:
            slides = [
                n for n in zf.namelist()
                if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)
            ]
            slides.sort(key=lambda n: int(re.search(r"slide(\d+)\.xml", n).group(1)))
            out: list[str] = []
            for idx, sfile in enumerate(slides, start=1):
                root = ET.fromstring(zf.read(sfile))
                lines: list[str] = []
                for p in root.iter():
                    if p.tag.endswith("}p") or p.tag == "p":
                        txt = "".join(t.text or "" for t in p.iter() if t.tag.endswith("}t") or t.tag == "t").strip()
                        if txt:
                            lines.append(txt)
                if lines:
                    out.append(f"[Слайд {idx}]\n" + "\n".join(lines))
            return "\n\n".join(out).strip() or "Презентация не содержит текста."

    def _parse_odf(self, file_path: str) -> str:
        with zipfile.ZipFile(file_path, "r") as zf:
            if "content.xml" not in zf.namelist():
                return "Файл OpenDocument не содержит content.xml."
            root = ET.fromstring(zf.read("content.xml"))
            lines: list[str] = []
            for el in root.iter():
                tag = el.tag.rsplit("}", 1)[-1]
                if tag in ("p", "h"):
                    txt = "".join(el.itertext()).strip()
                    if txt:
                        lines.append(txt)
            return "\n".join(lines).strip() or "Документ OpenDocument пуст."

    def _parse_rtf(self, file_path: str) -> str:
        with open(file_path, "rb") as f:
            raw = f.read().decode("latin1", errors="ignore")
        cleaned = _RTF_SKIP_GROUPS_RE.sub("", raw)
        cleaned = cleaned.replace("\\par", "\n").replace("\\line", "\n").replace("\\tab", "\t")

        def _dec_uni(m):
            code = int(m.group(1))
            if code < 0:
                code += 65536
            try:
                return chr(code)
            except ValueError:
                return ""

        cleaned = _RTF_UNI_RE.sub(_dec_uni, cleaned)
        cleaned = _RTF_HEX_RE.sub(lambda m: bytes([int(m.group(1), 16)]).decode("cp1251", errors="ignore"), cleaned)
        cleaned = _RTF_CTRL_RE.sub("", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        return cleaned.strip()

    def _parse_fb2(self, file_path: str) -> str:
        with open(file_path, "rb") as f:
            raw = f.read()
        root = ET.fromstring(raw)
        lines: list[str] = []
        for el in root.iter():
            tag = el.tag.rsplit("}", 1)[-1].lower()
            if tag in ("book-title", "p", "v", "subtitle"):
                txt = "".join(el.itertext()).strip()
                if txt:
                    lines.append(txt)
        return "\n".join(lines).strip()

    def _parse_epub(self, file_path: str) -> str:
        from bs4 import BeautifulSoup
        with zipfile.ZipFile(file_path, "r") as zf:
            html_files = sorted(
                n for n in zf.namelist()
                if n.lower().endswith((".xhtml", ".html", ".htm"))
            )
            parts: list[str] = []
            total_chars = 0
            for hf in html_files:
                soup = BeautifulSoup(zf.read(hf), "html.parser")
                txt = soup.get_text("\n", strip=True)
                if txt:
                    parts.append(txt)
                    total_chars += len(txt)
                if total_chars > 120000:
                    break
            return "\n\n".join(parts).strip()

    def _parse_eml(self, file_path: str) -> str:
        with open(file_path, "rb") as f:
            msg = email.message_from_binary_file(f, policy=policy.default)
        headers = [
            f"From: {msg.get('From', '')}",
            f"To: {msg.get('To', '')}",
            f"Date: {msg.get('Date', '')}",
            f"Subject: {msg.get('Subject', '')}",
        ]
        body_parts: list[str] = []
        if msg.is_multipart():
            for part in msg.walk():
                ctype = part.get_content_type()
                if ctype == "text/plain" and not part.get_filename():
                    content = part.get_content()
                    if content:
                        body_parts.append(str(content).strip())
        else:
            content = msg.get_content()
            if content:
                body_parts.append(str(content).strip())
        return "\n".join(headers) + "\n\n" + "\n\n".join(body_parts).strip()

    def _parse_zip(self, file_path: str) -> str:
        with zipfile.ZipFile(file_path, "r") as zf:
            infos = zf.infolist()
            listing = [f"- {info.filename} ({info.file_size} B)" for info in infos[:60]]
            sections = [f"Содержимое ZIP-архива (файлов: {len(infos)}):\n" + "\n".join(listing)]
            extracted_chars = 0
            for info in infos[:25]:
                if info.is_dir() or info.file_size > 120000:
                    continue
                ext = os.path.splitext(info.filename)[1].lower()
                base = os.path.basename(info.filename).lower()
                if ext in TEXT_EXTENSIONS or base in EXTENSIONLESS_TEXT_NAMES:
                    raw = zf.read(info.filename)
                    txt = raw.decode("utf-8", errors="replace").strip()
                    if txt:
                        snippet = txt[:4000]
                        sections.append(f"--- {info.filename} ---\n{snippet}")
                        extracted_chars += len(snippet)
                        if extracted_chars >= 24000:
                            break
            return "\n\n".join(sections)

    def _parse_image(self, file_path: str) -> str:
        self._init_ocr()
        if self.ocr is None:
            return "Модуль OCR не загружен."

        result, _ = self.ocr(file_path)
        if result:
            return "\n".join([line[1] for line in result]).strip()
        return "Текст на изображении не найден."
