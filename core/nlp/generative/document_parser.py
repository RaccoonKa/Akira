import importlib.util
import os
from core.logger import get_logger

logger = get_logger("document_parser")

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

        ext = os.path.splitext(file_path)[1].lower()

        try:
            text_exts = {
                '.txt', '.md', '.py', '.cs', '.js', '.ts', '.tsx', '.jsx',
                '.json', '.csv', '.log', '.yaml', '.yml', '.toml', '.ini',
                '.xml', '.html', '.css', '.scss', '.sql', '.sh', '.bat',
                '.ps1', '.c', '.h', '.cpp', '.hpp', '.java', '.go', '.rs',
                '.pas', '.dpr', '.dpk', '.dfm', '.inc', '.pp', '.lpr',
            }
            if ext in text_exts:
                return self._parse_txt(file_path)
            elif ext == '.pdf':
                return self._parse_pdf(file_path)
            elif ext in ['.docx', '.doc']:
                return self._parse_docx(file_path)
            elif ext in ['.png', '.jpg', '.jpeg', '.bmp', '.webp']:
                return self._parse_image(file_path)
            else:
                return f"Формат {ext} пока не поддерживается."
        except Exception as e:
            logger.warning("[DocumentParser Error] (%s): %s", file_path, e)
            return f"Ошибка при чтении файла: {e}"

    def _parse_txt(self, file_path):
        with open(file_path, 'rb') as f:
            raw = f.read()
        for enc in ('utf-8-sig', 'cp1251'):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode('utf-8', errors='replace')

    def _parse_pdf(self, file_path):
        if importlib.util.find_spec("pypdf") is None:
            return "Библиотека pypdf не установлена."

        from pypdf import PdfReader
        text = ""
        with open(file_path, 'rb') as f:
            reader = PdfReader(f)
            for page in reader.pages:
                extracted = page.extract_text()
                if extracted:
                    text += extracted + "\n"

        if not text.strip():
            return "В этом PDF нет текстового слоя."
        return text.strip()

    def _parse_docx(self, file_path):
        if importlib.util.find_spec("docx") is None:
            return "Библиотека python-docx не установлена."

        import docx
        doc = docx.Document(file_path)
        return "\n".join([p.text for p in doc.paragraphs]).strip()

    def _parse_image(self, file_path):
        self._init_ocr()
        if self.ocr is None:
            return "Модуль OCR не загружен."

        result, _ = self.ocr(file_path)
        if result:
            return "\n".join([line[1] for line in result]).strip()
        return "Текст на изображении не найден."