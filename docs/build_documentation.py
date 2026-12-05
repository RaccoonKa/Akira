import re
from datetime import datetime
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_LINE_SPACING, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "docs" / "Akira_Documentation.md"
OUTPUT = ROOT / "documentation" / "Akira_Documentation.docx"

INK = "111827"
MUTED = "6B7280"
DARK = "090B12"
PANEL = "181C29"
GOLD = "D4A017"
AMBER = "FACC15"
SAND = "FBF8F0"
LINE = "E5E7EB"
CYAN = "0891B2"
ROSE = "E11D48"
VIOLET = "7C3AED"

BODY_FONT = "Calibri"
CODE_FONT = "Consolas"

CALLOUT_STYLES = {
    "TIP": ("FFFBEB", GOLD, "92400E", "💡"),
    "WARNING": ("FFF1F2", ROSE, "9F1239", "⚠️"),
    "NOTE": ("ECFEFF", CYAN, "155E75", "ℹ️"),
    "IMPORTANT": ("F5F3FF", VIOLET, "5B21B6", "📌"),
}

TABLE_WIDTHS = {
    2: (5.6, 11.2),
    3: (4.0, 5.2, 7.6),
    4: (3.3, 5.4, 4.3, 3.8),
}


def set_run_fonts(run, name=BODY_FONT, size=None, color=None, bold=None, italic=None):
    run.font.name = name
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), name)
    run._element.get_or_add_rPr().rFonts.set(qn("w:cs"), name)
    if size is not None:
        run.font.size = Pt(size)
    if color is not None:
        run.font.color.rgb = RGBColor.from_string(color)
    if bold is not None:
        run.bold = bold
    if italic is not None:
        run.italic = italic


def shade_cell(cell, color):
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), color)
    tc_pr.append(shd)


def set_cell_margins(cell, top=90, left=130, bottom=90, right=130):
    tc_pr = cell._tc.get_or_add_tcPr()
    mar = OxmlElement("w:tcMar")
    for edge, value in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        node = OxmlElement(f"w:{edge}")
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")
        mar.append(node)
    tc_pr.append(mar)


def set_table_borders(table, color=LINE, size=4):
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        node = OxmlElement(f"w:{edge}")
        node.set(qn("w:val"), "single")
        node.set(qn("w:sz"), str(size))
        node.set(qn("w:space"), "0")
        node.set(qn("w:color"), color)
        borders.append(node)
    tbl_pr.append(borders)


def remove_table_borders(table):
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        node = OxmlElement(f"w:{edge}")
        node.set(qn("w:val"), "nil")
        borders.append(node)
    tbl_pr.append(borders)


def set_cell_left_border(cell, color, size=24):
    tc_pr = cell._tc.get_or_add_tcPr()
    borders = OxmlElement("w:tcBorders")
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), str(size))
    left.set(qn("w:space"), "0")
    left.set(qn("w:color"), color)
    borders.append(left)
    tc_pr.append(borders)


def fix_table_layout(table, widths):
    tbl_pr = table._tbl.tblPr
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tbl_pr.append(layout)
    table.autofit = False
    for index, width in enumerate(widths):
        if index < len(table.columns):
            table.columns[index].width = Cm(width)
    for row in table.rows:
        for index, width in enumerate(widths):
            if index < len(row.cells):
                row.cells[index].width = Cm(width)


def mark_header_row(row):
    tr_pr = row._tr.get_or_add_trPr()
    header = OxmlElement("w:tblHeader")
    header.set(qn("w:val"), "true")
    tr_pr.append(header)


def prevent_row_split(row):
    tr_pr = row._tr.get_or_add_trPr()
    cant = OxmlElement("w:cantSplit")
    cant.set(qn("w:val"), "true")
    tr_pr.append(cant)


def add_inline_runs(paragraph, text, size=10.5, color=INK, bold=False):
    pattern = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)")
    position = 0
    for match in pattern.finditer(text):
        if match.start() > position:
            run = paragraph.add_run(text[position:match.start()])
            set_run_fonts(run, size=size, color=color, bold=bold)
        token = match.group(0)
        if token.startswith("**"):
            run = paragraph.add_run(token[2:-2])
            set_run_fonts(run, size=size, color=color, bold=True)
        elif token.startswith("`"):
            run = paragraph.add_run(token[1:-1])
            set_run_fonts(run, name=CODE_FONT, size=max(8.5, size - 1.2), color="9A3412")
        else:
            run = paragraph.add_run(token[1:-1])
            set_run_fonts(run, size=size, color=color, italic=True, bold=bold)
        position = match.end()
    if position < len(text):
        run = paragraph.add_run(text[position:])
        set_run_fonts(run, size=size, color=color, bold=bold)


def add_body_paragraph(doc, text, space_after=4, keep_with_next=False):
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(space_after)
    paragraph.paragraph_format.line_spacing = 1.12
    paragraph.paragraph_format.keep_with_next = keep_with_next
    add_inline_runs(paragraph, text, size=10)
    return paragraph


def add_bullet(doc, text, marker="•"):
    paragraph = doc.add_paragraph()
    fmt = paragraph.paragraph_format
    fmt.left_indent = Cm(0.6)
    fmt.first_line_indent = Cm(-0.35)
    fmt.space_after = Pt(2)
    fmt.line_spacing = 1.08
    run = paragraph.add_run(f"{marker}  ")
    set_run_fonts(run, size=10, color=GOLD, bold=True)
    add_inline_runs(paragraph, text, size=10)
    return paragraph


def add_numbered(doc, number, text):
    paragraph = doc.add_paragraph()
    fmt = paragraph.paragraph_format
    fmt.left_indent = Cm(0.7)
    fmt.first_line_indent = Cm(-0.5)
    fmt.space_after = Pt(2)
    fmt.line_spacing = 1.08
    run = paragraph.add_run(f"{number}.  ")
    set_run_fonts(run, size=10, color=GOLD, bold=True)
    add_inline_runs(paragraph, text, size=10)
    return paragraph


def add_heading_one(doc, text, first=False):
    if not first:
        doc.add_page_break()
    paragraph = doc.add_heading(level=1)
    paragraph.paragraph_format.space_before = Pt(0)
    paragraph.paragraph_format.space_after = Pt(10)
    paragraph.paragraph_format.keep_with_next = True
    run = paragraph.add_run(text)
    set_run_fonts(run, size=19, color=DARK, bold=True)
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "12")
    bottom.set(qn("w:space"), "6")
    bottom.set(qn("w:color"), GOLD)
    borders.append(bottom)
    p_pr.append(borders)
    return paragraph


def add_heading_two(doc, text):
    paragraph = doc.add_heading(level=2)
    paragraph.paragraph_format.space_before = Pt(12)
    paragraph.paragraph_format.space_after = Pt(5)
    paragraph.paragraph_format.keep_with_next = True
    run = paragraph.add_run(text)
    set_run_fonts(run, size=13.5, color="A16207", bold=True)
    return paragraph


def add_heading_three(doc, text):
    paragraph = doc.add_heading(level=3)
    paragraph.paragraph_format.space_before = Pt(9)
    paragraph.paragraph_format.space_after = Pt(4)
    paragraph.paragraph_format.keep_with_next = True
    run = paragraph.add_run(text)
    set_run_fonts(run, size=11.5, color=INK, bold=True)
    return paragraph


def add_table_spacer(doc, points=4):
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.space_before = Pt(0)
    paragraph.paragraph_format.space_after = Pt(0)
    paragraph.paragraph_format.line_spacing = Pt(points)
    return paragraph


def add_markdown_table(doc, rows):
    if not rows:
        return
    columns = max(len(row) for row in rows)
    normalized = [row + [""] * (columns - len(row)) for row in rows]
    table = doc.add_table(rows=len(normalized), cols=columns)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_table_borders(table)
    widths = TABLE_WIDTHS.get(columns, tuple([16.8 / columns] * columns))
    fix_table_layout(table, widths)
    mark_header_row(table.rows[0])
    for row_index, values in enumerate(normalized):
        row = table.rows[row_index]
        prevent_row_split(row)
        for column_index, value in enumerate(values):
            cell = row.cells[column_index]
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            set_cell_margins(cell)
            paragraph = cell.paragraphs[0]
            paragraph.paragraph_format.space_after = Pt(0)
            paragraph.paragraph_format.space_before = Pt(0)
            paragraph.paragraph_format.line_spacing = 1.05
            if row_index == 0:
                shade_cell(cell, PANEL)
                add_inline_runs(paragraph, value, size=9, color=AMBER, bold=True)
            else:
                if row_index % 2 == 0:
                    shade_cell(cell, SAND)
                add_inline_runs(
                    paragraph,
                    value,
                    size=9,
                    color=INK,
                    bold=(column_index == 0 and columns <= 4),
                )
    add_table_spacer(doc)


def add_callout(doc, kind, title, text):
    fill, accent, title_color, icon = CALLOUT_STYLES.get(kind, CALLOUT_STYLES["NOTE"])
    table = doc.add_table(rows=1, cols=1)
    remove_table_borders(table)
    fix_table_layout(table, (16.8,))
    cell = table.rows[0].cells[0]
    shade_cell(cell, fill)
    set_cell_left_border(cell, accent)
    set_cell_margins(cell, top=140, left=190, bottom=140, right=190)
    paragraph = cell.paragraphs[0]
    paragraph.paragraph_format.space_after = Pt(3)
    paragraph.paragraph_format.line_spacing = 1.1
    if title:
        run = paragraph.add_run(f"{icon}  {title}")
        set_run_fonts(run, size=10.5, color=title_color, bold=True)
    if text:
        body = cell.add_paragraph()
        body.paragraph_format.space_after = Pt(0)
        body.paragraph_format.line_spacing = 1.15
        add_inline_runs(body, text, size=10, color="374151")
    add_table_spacer(doc)


def add_code_block(doc, code, language=""):
    table = doc.add_table(rows=1, cols=1)
    remove_table_borders(table)
    fix_table_layout(table, (16.8,))
    cell = table.rows[0].cells[0]
    shade_cell(cell, "0F172A")
    set_cell_margins(cell, top=150, left=190, bottom=150, right=190)
    first = True
    if language:
        paragraph = cell.paragraphs[0]
        paragraph.paragraph_format.space_after = Pt(3)
        paragraph.paragraph_format.line_spacing = 1.0
        run = paragraph.add_run(language.upper())
        set_run_fonts(run, name=CODE_FONT, size=8, color="67E8F9", bold=True)
        first = False
    lines = code.splitlines() or [""]
    for line in lines:
        if first:
            paragraph = cell.paragraphs[0]
            first = False
        else:
            paragraph = cell.add_paragraph()
        paragraph.paragraph_format.space_before = Pt(0)
        paragraph.paragraph_format.space_after = Pt(0)
        paragraph.paragraph_format.line_spacing = 1.0
        run = paragraph.add_run(line if line else " ")
        set_run_fonts(run, name=CODE_FONT, size=8.5, color="E2E8F0")
    add_table_spacer(doc, 6)


def add_divider(doc):
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.space_before = Pt(4)
    paragraph.paragraph_format.space_after = Pt(6)
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "8")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), GOLD)
    borders.append(bottom)
    p_pr.append(borders)


def add_field(paragraph, instruction, size=8, color="94A3B8"):
    run_begin = paragraph.add_run()
    set_run_fonts(run_begin, size=size, color=color)
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    run_begin._r.append(begin)
    run_instr = paragraph.add_run()
    set_run_fonts(run_instr, size=size, color=color)
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = instruction
    run_instr._r.append(instr)
    run_sep = paragraph.add_run()
    set_run_fonts(run_sep, size=size, color=color)
    sep = OxmlElement("w:fldChar")
    sep.set(qn("w:fldCharType"), "separate")
    run_sep._r.append(sep)
    run_text = paragraph.add_run("1")
    set_run_fonts(run_text, size=size, color=color)
    run_end = paragraph.add_run()
    set_run_fonts(run_end, size=size, color=color)
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run_end._r.append(end)


def add_bottom_border(paragraph, color=LINE, size=4, space=2):
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), str(size))
    bottom.set(qn("w:space"), str(space))
    bottom.set(qn("w:color"), color)
    borders.append(bottom)
    p_pr.append(borders)


def configure_document():
    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.2)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(2.0)
    section.right_margin = Cm(2.0)
    section.header_distance = Cm(1.0)
    section.footer_distance = Cm(0.9)
    section.different_first_page_header_footer = True

    normal = doc.styles["Normal"]
    normal.font.name = BODY_FONT
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = RGBColor.from_string(INK)
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.15

    for style_name, size, color in (
        ("Heading 1", 19, DARK),
        ("Heading 2", 13.5, "A16207"),
        ("Heading 3", 11.5, INK),
    ):
        style = doc.styles[style_name]
        style.font.name = BODY_FONT
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor.from_string(color)
        style.paragraph_format.keep_with_next = True

    properties = doc.core_properties
    properties.title = "Akira — системная документация и руководство пользователя"
    properties.subject = "Архитектура, возможности и настройка цифрового компаньона Akira"
    properties.author = "Akira (актуализация), Светозар (RaccoonKa)"
    properties.keywords = "Akira, AI companion, IDE Bridge, память, Telegram, голосовой ассистент"
    properties.comments = "Редакция 6.0 для Akira 5.2.0"
    properties.created = datetime(2026, 11, 30, 12, 0, 0)
    properties.modified = datetime(2026, 11, 30, 12, 0, 0)
    return doc


def configure_header_footer(section):
    header = section.header
    header_paragraph = header.paragraphs[0]
    header_paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    header_paragraph.paragraph_format.space_after = Pt(2)
    run = header_paragraph.add_run("AKIRA • Системная документация и руководство пользователя")
    set_run_fonts(run, size=8, color="94A3B8")
    add_bottom_border(header_paragraph, LINE, 4, 2)

    footer = section.footer
    footer.paragraphs[0].text = ""
    footer.paragraphs[0].paragraph_format.space_before = Pt(0)
    footer.paragraphs[0].paragraph_format.space_after = Pt(0)
    footer_table = footer.add_table(rows=1, cols=2, width=Cm(17.0))
    footer_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    remove_table_borders(footer_table)
    fix_table_layout(footer_table, (12.0, 5.0))
    left_cell, right_cell = footer_table.rows[0].cells
    set_cell_margins(left_cell, 40, 0, 0, 0)
    set_cell_margins(right_cell, 40, 0, 0, 0)
    left_p = left_cell.paragraphs[0]
    left_p.paragraph_format.space_after = Pt(0)
    run = left_p.add_run("Разработчик: Светозар (RaccoonKa) • Проект AKIRA 2026")
    set_run_fonts(run, size=8, color="94A3B8")
    right_p = right_cell.paragraphs[0]
    right_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    right_p.paragraph_format.space_after = Pt(0)
    run = right_p.add_run("Страница ")
    set_run_fonts(run, size=8, color="94A3B8")
    add_field(right_p, "PAGE", size=8, color="94A3B8")
    run = right_p.add_run(" из ")
    set_run_fonts(run, size=8, color="94A3B8")
    add_field(right_p, "NUMPAGES", size=8, color="94A3B8")

    first_footer = section.first_page_footer
    first_footer.is_linked_to_previous = False
    first_paragraph = first_footer.paragraphs[0]
    first_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = first_paragraph.add_run("Конфиденциально • Внутренняя проектная документация экосистемы Akira")
    set_run_fonts(run, size=8, color="94A3B8")


def add_info_table(doc, rows):
    table = doc.add_table(rows=len(rows), cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_table_borders(table, LINE, 4)
    fix_table_layout(table, (4.4, 12.4))
    for index, (label, value) in enumerate(rows):
        row = table.rows[index]
        prevent_row_split(row)
        left = row.cells[0]
        right = row.cells[1]
        shade_cell(left, SAND)
        set_cell_margins(left, 100, 140, 100, 140)
        set_cell_margins(right, 100, 140, 100, 140)
        left.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        right.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        paragraph = left.paragraphs[0]
        paragraph.paragraph_format.space_after = Pt(0)
        run = paragraph.add_run(label)
        set_run_fonts(run, size=9, color=DARK, bold=True)
        paragraph = right.paragraphs[0]
        paragraph.paragraph_format.space_after = Pt(0)
        add_inline_runs(paragraph, value, size=9, color="374151")
    return table


def add_cover(doc):
    hero = doc.add_table(rows=1, cols=1)
    remove_table_borders(hero)
    fix_table_layout(hero, (17.0,))
    cell = hero.rows[0].cells[0]
    shade_cell(cell, DARK)
    set_cell_margins(cell, top=420, left=420, bottom=420, right=420)
    tr_pr = hero.rows[0]._tr.get_or_add_trPr()
    height = OxmlElement("w:trHeight")
    height.set(qn("w:val"), str(int(10.4 * 567)))
    height.set(qn("w:hRule"), "atLeast")
    tr_pr.append(height)

    paragraph = cell.paragraphs[0]
    paragraph.paragraph_format.space_after = Pt(18)
    run = paragraph.add_run("CYBER-COMPANION ARCHITECTURE • OFFICIAL USER MANUAL")
    set_run_fonts(run, size=8.5, color="67E8F9", bold=True)

    paragraph = cell.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(2)
    run = paragraph.add_run("AKIRA")
    set_run_fonts(run, size=52, color=AMBER, bold=True)

    paragraph = cell.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(16)
    paragraph.paragraph_format.line_spacing = 1.15
    run = paragraph.add_run(
        "Интеллектуальная голосовая личность-компаньон и программная экосистема "
        "глубокого управления рабочей станцией"
    )
    set_run_fonts(run, size=15, color="F8FAFC", bold=False)

    rule = cell.add_paragraph()
    rule.paragraph_format.space_after = Pt(12)
    add_bottom_border(rule, GOLD, 12, 1)

    paragraph = cell.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(0)
    run = paragraph.add_run("Редакция 6.0 • Akira v5.2.0 • 30 ноября 2026")
    set_run_fonts(run, size=9.5, color="CBD5E1")

    add_table_spacer(doc, 12)

    add_info_table(doc, [
        ("Архитектура ядра", "Гибридный мультимодельный ИИ: GigaChat Hikari и RouterAI (Kasumi, Ginga, Uchū) с автоматическим самолечением моделей"),
        ("Голосовой стек", "Локальный Piper INT8 на CUDA и DirectML, Vosk STT, ASR-корректор, живой смех и ночной шёпот"),
        ("Компьютерное зрение", "MediaPipe: жесты, Face ID, присутствие, охранный контур и забота о зрении"),
        ("Мобильный шлюз", "Telegram через WebSocket без белого IP, QR-сопряжение, облачный контур и синхронизация памяти"),
        ("Память и знания", "Портрет пользователя, Open Loops, эпизодическая хроника, FTS5-поиск и Lore RAG"),
        ("IDE Bridge", "Локальный OpenAI-совместимый сервер 127.0.0.1:11435 для VS Code и Google Antigravity IDE"),
        ("Создатель", "Светозар (RaccoonKa) • Редакция документации 6.0 • 2026"),
    ])

    add_table_spacer(doc, 10)
    paragraph = doc.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.paragraph_format.space_before = Pt(6)
    paragraph.paragraph_format.space_after = Pt(2)
    run = paragraph.add_run("РЕДАКЦИЯ ДОКУМЕНТАЦИИ 6.0")
    set_run_fonts(run, size=10, color="A16207", bold=True)
    paragraph = doc.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.paragraph_format.space_after = Pt(0)
    run = paragraph.add_run("30 ноября 2026 • Akira 5.2.0 • Windows и Linux")
    set_run_fonts(run, size=8.5, color=MUTED)
    doc.add_page_break()


def add_toc(doc, chapters):
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.space_after = Pt(3)
    run = paragraph.add_run("Содержание документации")
    set_run_fonts(run, size=20, color=DARK, bold=True)
    add_bottom_border(paragraph, GOLD, 12, 3)

    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.space_before = Pt(4)
    paragraph.paragraph_format.space_after = Pt(6)
    add_inline_runs(
        paragraph,
        "Руководство описывает архитектуру, функциональные блоки, порядок настройки и полный справочник "
        "возможностей цифрового компаньона Акира. Материал обновлён под Akira 5.2.0 и редакцию 6.0.",
        size=9.5,
        color="4B5563",
    )

    table = doc.add_table(rows=1, cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_table_borders(table)
    fix_table_layout(table, (6.5, 10.3))
    mark_header_row(table.rows[0])
    for index, label in enumerate(("Раздел", "Краткое содержание")):
        cell = table.rows[0].cells[index]
        shade_cell(cell, PANEL)
        set_cell_margins(cell, 65, 110, 65, 110)
        paragraph = cell.paragraphs[0]
        paragraph.paragraph_format.space_after = Pt(0)
        run = paragraph.add_run(label)
        set_run_fonts(run, size=8.5, color=AMBER, bold=True)

    for chapter_index, (title, summary) in enumerate(chapters, start=1):
        row = table.add_row()
        prevent_row_split(row)
        for cell in row.cells:
            set_cell_margins(cell, 52, 110, 52, 110)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            if chapter_index % 2 == 0:
                shade_cell(cell, SAND)
        left = row.cells[0].paragraphs[0]
        left.paragraph_format.space_after = Pt(0)
        left.paragraph_format.line_spacing = 1.0
        match = re.match(r"^(\d+)\.\s*(.*)$", title)
        if match:
            run = left.add_run(f"{match.group(1)}. ")
            set_run_fonts(run, size=8.5, color=GOLD, bold=True)
            run = left.add_run(match.group(2))
            set_run_fonts(run, size=8.5, color=DARK, bold=True)
        else:
            run = left.add_run(title)
            set_run_fonts(run, size=8.5, color=DARK, bold=True)
        right = row.cells[1].paragraphs[0]
        right.paragraph_format.space_after = Pt(0)
        right.paragraph_format.line_spacing = 1.02
        add_inline_runs(right, summary, size=8.0, color="4B5563")
    doc.add_page_break()


def parse_markdown(path):
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    blocks = []
    pending_summary = None
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if not stripped:
            index += 1
            continue

        summary_match = re.match(r"<!--\s*summary:\s*(.*?)\s*-->", stripped, re.IGNORECASE)
        if summary_match:
            summary = summary_match.group(1).strip()
            if blocks and blocks[-1][0] == "h1" and not blocks[-1][2]:
                blocks[-1] = ("h1", blocks[-1][1], summary)
            else:
                pending_summary = summary
            index += 1
            continue

        if stripped.startswith("```"):
            language = stripped[3:].strip()
            code_lines = []
            index += 1
            while index < len(lines) and not lines[index].strip().startswith("```"):
                code_lines.append(lines[index])
                index += 1
            index += 1
            blocks.append(("code", language, "\n".join(code_lines)))
            continue

        if stripped.startswith("|"):
            table_lines = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                table_lines.append(lines[index].strip())
                index += 1
            rows = []
            for line_index, table_line in enumerate(table_lines):
                if line_index == 1 and re.match(r"^\|[\s:|-]+\|$", table_line):
                    continue
                rows.append([cell.strip() for cell in table_line.strip("|").split("|")])
            blocks.append(("table", rows))
            continue

        if stripped.startswith(">"):
            quote_lines = []
            while index < len(lines) and lines[index].strip().startswith(">"):
                quote_lines.append(lines[index].strip()[1:].strip())
                index += 1
            heading = quote_lines[0] if quote_lines else ""
            kind = "NOTE"
            title = ""
            match = re.match(r"\[!(TIP|NOTE|WARNING|IMPORTANT)\]\s*(.*)", heading, re.IGNORECASE)
            if match:
                kind = match.group(1).upper()
                title = match.group(2).strip()
                text = " ".join(quote_lines[1:]).strip()
            else:
                text = " ".join(quote_lines).strip()
            blocks.append(("callout", kind, title, text))
            continue

        if stripped.startswith("# "):
            blocks.append(("h1", stripped[2:].strip(), pending_summary))
            pending_summary = None
            index += 1
            continue

        if stripped.startswith("## "):
            blocks.append(("h2", stripped[3:].strip()))
            index += 1
            continue

        if stripped.startswith("### "):
            blocks.append(("h3", stripped[4:].strip()))
            index += 1
            continue

        if stripped == "---":
            blocks.append(("divider",))
            index += 1
            continue

        if re.match(r"^[-*]\s+", stripped):
            blocks.append(("bullet", re.sub(r"^[-*]\s+", "", stripped)))
            index += 1
            continue

        number_match = re.match(r"^(\d+)\.\s+(.*)$", stripped)
        if number_match:
            blocks.append(("number", number_match.group(1), number_match.group(2)))
            index += 1
            continue

        paragraph_lines = [stripped]
        index += 1
        while index < len(lines):
            candidate = lines[index].strip()
            if not candidate:
                break
            if (
                candidate.startswith(("#", "```", ">", "|", "---"))
                or re.match(r"^[-*]\s+", candidate)
                or re.match(r"^\d+\.\s+", candidate)
            ):
                break
            paragraph_lines.append(candidate)
            index += 1
        blocks.append(("p", " ".join(paragraph_lines)))
    return blocks


def render_blocks(doc, blocks):
    first_h1 = True
    for block in blocks:
        kind = block[0]
        if kind == "h1":
            add_heading_one(doc, block[1], first=first_h1)
            first_h1 = False
        elif kind == "h2":
            add_heading_two(doc, block[1])
        elif kind == "h3":
            add_heading_three(doc, block[1])
        elif kind == "p":
            add_body_paragraph(doc, block[1])
        elif kind == "bullet":
            add_bullet(doc, block[1])
        elif kind == "number":
            add_numbered(doc, block[1], block[2])
        elif kind == "table":
            add_markdown_table(doc, block[1])
        elif kind == "callout":
            add_callout(doc, block[1], block[2], block[3])
        elif kind == "code":
            add_code_block(doc, block[2], block[1])
        elif kind == "divider":
            add_divider(doc)


def main():
    if not SOURCE.exists():
        raise FileNotFoundError(f"Не найден исходник документации: {SOURCE}")
    blocks = parse_markdown(SOURCE)
    chapters = [(block[1], block[2] or "") for block in blocks if block[0] == "h1"]
    if not chapters:
        raise ValueError("В исходнике не найдено ни одной главы первого уровня")

    doc = configure_document()
    configure_header_footer(doc.sections[0])
    add_cover(doc)
    add_toc(doc, chapters)
    render_blocks(doc, blocks)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    doc.save(OUTPUT)
    print(f"Документация собрана: {OUTPUT}")
    print(f"Глав: {len(chapters)} • Абзацев и блоков: {len(blocks)}")


if __name__ == "__main__":
    main()






