from __future__ import annotations

import datetime
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

import pymupdf
from docx import Document as DocxDocument

from app.db import get_connection, init_db


# Регулярные выражения для структуры НПА РК (формат ИПС «Әділет» и приказов МНВО)
PAGE_FOOTER_RE = re.compile(r"^\s*\d+\s*/\s*\d+\s*$")
WATERMARK_RE = re.compile(r"^\s*(НЦПС|«Әділет»|НЦПС\s*«Әділет»)\s*$", re.IGNORECASE)

PART_RE = re.compile(r"^(ОБЩАЯ ЧАСТЬ|ОСОБЕННАЯ ЧАСТЬ)\s*$")
SECTION_RE = re.compile(r"^РАЗДЕЛ\s+(\d+(?:-\d+)?)\.\s*(.*)$", re.IGNORECASE)
CHAPTER_RE = re.compile(r"^Глава\s+(\d+(?:-\d+)?)\.\s*(.*)$")
ARTICLE_RE = re.compile(r"^Статья\s+(\d+(?:-\d+)?)\.\s*(.*)$")

# Строка-сноска (включая редкие опечатки в PDF без точки, как «Сноска Статья 141»)
FOOTNOTE_START_RE = re.compile(
    r"^(?:Сноска\.?(?:\s|$)|Статья\s+\d+(?:-\d+)?\s+с\s+изменени)", re.IGNORECASE
)
NOTE_HEADER_RE = re.compile(
    r"^Примечание\s+(?:ИЗПИ|РЦПИ)!?\s*$|^Примечание\.?\s*", re.IGNORECASE
)

# Пункты вида «1. », «1-1. », «17-5. » (но не «1.1.» и не годы «2025.»)
CLAUSE_RE = re.compile(r"^(\d{1,3}(?:-\d{1,2})?)\.\s+(.+)$")
# Подпункты вида «1) », «1-1) », «53-10) »
SUBCLAUSE_RE = re.compile(r"^(\d{1,3}(?:-\d{1,2})?)\)\s+(.+)$")

# Даты вступления в силу / действия
FUTURE_DATE_RE = re.compile(
    r"(?:вводится\s+в\s+действие\s+(?:с|до)|действует\s+до|с)\s+(\d{2})\.(\d{2})\.(\d{4})",
    re.IGNORECASE,
)
SUSPENDED_RE = re.compile(
    r"(?:приостановлен[оаы]?|проверк[еи]\s+конституционности|предусматривается\s+(?:изменени|дополнить|исключить|в\s+редакции))",
    re.IGNORECASE,
)
EXCLUDED_ARTICLE_RE = re.compile(
    r"Статья\s+\d+(?:-\d+)?\s+исключен[ао]?\s+Законом", re.IGNORECASE
)

# Для определения, что примечание ИЗПИ относится к СЛЕДУЮЩЕЙ статье
NEXT_ARTICLE_NOTE_RE = re.compile(
    r"^\s*(?:Статья|Статью|Главу)\s+\d+(?:-\d+)?\s+предусматривается",
    re.IGNORECASE,
)


@dataclass
class ParsedClause:
    clause_num: str
    text: str
    page_num: int


@dataclass
class ParsedArticle:
    section: str
    chapter: str
    article_num: str
    article_title: str
    full_text: str
    notes_history: str
    has_deferred_changes: bool
    deferred_warning: str
    is_excluded: bool
    page_start: int
    page_end: int
    clauses: List[ParsedClause] = field(default_factory=list)


@dataclass
class ParsedAct:
    title: str
    short_name: str
    doc_type: str
    source_filename: str
    total_pages: int
    articles: List[ParsedArticle]


def _clean_line(line: str) -> str:
    return re.sub(r"[ \t]+", " ", line).strip()


def extract_pdf_lines(pdf_path: Path) -> Tuple[List[Tuple[int, str]], int]:
    """Извлекает строки с номерами страниц из PDF, отфильтровывая колонтитулы и водяные знаки."""
    doc = pymupdf.open(str(pdf_path))
    total_pages = len(doc)
    lines_with_pages: List[Tuple[int, str]] = []
    try:
        for page_idx in range(total_pages):
            page = doc[page_idx]
            page_num = page_idx + 1
            raw_text = page.get_text("text")
            for raw_line in raw_text.splitlines():
                line = _clean_line(raw_line)
                if not line:
                    continue
                if PAGE_FOOTER_RE.match(line) or WATERMARK_RE.match(line):
                    continue
                lines_with_pages.append((page_num, line))
    finally:
        doc.close()
    return lines_with_pages, total_pages


def extract_docx_lines(docx_path: Path) -> Tuple[List[Tuple[int, str]], int]:
    """Извлекает абзацы из DOCX (например, приказы МНВО РК)."""
    doc = DocxDocument(str(docx_path))
    lines_with_pages: List[Tuple[int, str]] = []
    for idx, para in enumerate(doc.paragraphs):
        line = _clean_line(para.text)
        if not line:
            continue
        # Приблизительная страница (для DOCX без рендера)
        approx_page = (idx // 30) + 1
        lines_with_pages.append((approx_page, line))
    total_pages = max((p for p, _ in lines_with_pages), default=1)
    return lines_with_pages, total_pages


def _detect_deferred_changes(notes_text: str, today: Optional[datetime.date] = None) -> Tuple[bool, str]:
    """Ищет в сносках и примечаниях нормы с отложенным вступлением в силу или приостановлением."""
    if not notes_text.strip():
        return False, ""
    ref_date = today or datetime.date.today()
    warnings: List[str] = []

    for block in notes_text.split("\n\n"):
        b = block.strip()
        if not b:
            continue
        found_future = False
        for m in FUTURE_DATE_RE.finditer(b):
            day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
            try:
                d = datetime.date(year, month, day)
                if d > ref_date:
                    found_future = True
                    break
            except ValueError:
                continue
        if found_future or SUSPENDED_RE.search(b):
            # Убираем лишние переводы строк
            clean_b = re.sub(r"\s+", " ", b)
            if clean_b not in warnings:
                warnings.append(clean_b)

    if warnings:
        return True, " | ".join(warnings)
    return False, ""


def _split_article_into_clauses(
    body_lines: List[Tuple[int, str]], article_num: str
) -> List[ParsedClause]:
    """Разбивает текст статьи (уже очищенный от сносок/примечаний) на пункты/подпункты."""
    if not body_lines:
        return []

    # Сначала пробуем разбить по пунктам верхнего уровня: «1. », «1-1. », «2. »
    top_clauses: List[Tuple[str, int, List[str]]] = []
    intro_lines: List[Tuple[int, str]] = []
    current_num: Optional[str] = None
    current_page: int = body_lines[0][0]
    current_buf: List[str] = []

    for page_num, line in body_lines:
        m = CLAUSE_RE.match(line)
        # Не считаем пунктом, если это строка с кавычки (например, цитата)
        if m and not line.startswith(('"', "«")):
            num_str = m.group(1)
            # Защита от случайных чисел в тексте: первый пункт обычно 1 или 1-1, либо последователен
            if current_num is None:
                if intro_lines:
                    top_clauses.append(("0", intro_lines[0][0], [l for _, l in intro_lines]))
                    intro_lines = []
            else:
                top_clauses.append((current_num, current_page, current_buf))
            current_num = num_str
            current_page = page_num
            current_buf = [line]
        else:
            if current_num is None:
                intro_lines.append((page_num, line))
            else:
                current_buf.append(line)

    if current_num is not None:
        top_clauses.append((current_num, current_page, current_buf))
    elif intro_lines:
        top_clauses.append(("0", intro_lines[0][0], [l for _, l in intro_lines]))

    # Теперь проверяем: если получился один большой пункт (например ст. 1 «Основные понятия» или ст. 5 «Компетенция» > 1800 симв.)
    # и внутри много подпунктов «1) », «2) » — разбиваем их на отдельные фрагменты для точного поиска.
    final_clauses: List[ParsedClause] = []
    for c_num, c_page, c_lines in top_clauses:
        joined = "\n".join(c_lines).strip()
        if len(joined) > 1800:
            sub_chunks = _split_by_subclauses(c_lines, c_num, c_page, body_lines)
            if len(sub_chunks) > 1:
                final_clauses.extend(sub_chunks)
                continue
        final_clauses.append(ParsedClause(clause_num=c_num, text=joined, page_num=c_page))

    return final_clauses


def _split_by_subclauses(
    c_lines: List[str],
    parent_num: str,
    default_page: int,
    all_body_lines: List[Tuple[int, str]],
) -> List[ParsedClause]:
    """Разбивает очень длинный пункт на подпункты вида '1)', '2-1)' с сохранением родительского префикса."""
    # Строим карту строка -> страница для точной привязки
    page_lookup = {}
    for p, l in all_body_lines:
        page_lookup.setdefault(l, p)

    chunks: List[ParsedClause] = []
    cur_sub: Optional[str] = None
    cur_page = default_page
    cur_buf: List[str] = []
    header_buf: List[str] = []

    for line in c_lines:
        m = SUBCLAUSE_RE.match(line)
        if m:
            if cur_sub is not None and cur_buf:
                ref = f"{parent_num} пп. {cur_sub})" if parent_num != "0" else f"пп. {cur_sub})"
                chunks.append(ParsedClause(clause_num=ref, text="\n".join(cur_buf).strip(), page_num=cur_page))
            elif header_buf:
                ref = parent_num if parent_num != "0" else "0"
                chunks.append(ParsedClause(clause_num=ref, text="\n".join(header_buf).strip(), page_num=default_page))
                header_buf = []
            cur_sub = m.group(1)
            cur_page = page_lookup.get(line, cur_page)
            cur_buf = [line]
        else:
            if cur_sub is None:
                header_buf.append(line)
            else:
                cur_buf.append(line)

    if cur_sub is not None and cur_buf:
        ref = f"{parent_num} пп. {cur_sub})" if parent_num != "0" else f"пп. {cur_sub})"
        chunks.append(ParsedClause(clause_num=ref, text="\n".join(cur_buf).strip(), page_num=cur_page))
    elif header_buf:
        chunks.append(ParsedClause(clause_num=parent_num, text="\n".join(header_buf).strip(), page_num=default_page))

    return chunks


def _extract_act_title(lines: List[Tuple[int, str]], fallback_name: str) -> Tuple[str, str]:
    """Определяет полное и краткое название акта из первых строк документа."""
    first_lines = [l for _, l in lines[:12]]
    if not first_lines:
        return fallback_name, fallback_name

    # Для НПА из Әділет первая строка — название, вторая — реквизиты («Закон РК от ...» / «Кодекс РК от ...»)
    title = first_lines[0]
    short_name = first_lines[0]
    if len(first_lines) > 1 and re.match(
        r"^(Закон|Кодекс|Приказ|Постановление)\s+Республики\s+Казахстан",
        first_lines[1],
        re.IGNORECASE,
    ):
        title = f"{first_lines[0]} ({first_lines[1].rstrip('.')})"
    return title, short_name


def parse_law_file(file_path: Path, doc_type: str = "law") -> ParsedAct:
    """Парсит PDF или DOCX нормативного правового акта в структурированный ParsedAct."""
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        lines, total_pages = extract_pdf_lines(file_path)
    elif suffix == ".docx":
        lines, total_pages = extract_docx_lines(file_path)
    else:
        raise ValueError(f"Неподдерживаемый формат файла: {suffix}")

    title, short_name = _extract_act_title(lines, file_path.stem.replace("_", " "))

    articles: List[ParsedArticle] = []

    current_section = ""
    current_chapter = ""

    # Состояние текущей собираемой статьи
    in_article = False
    cur_art_section = ""
    cur_art_chapter = ""
    cur_art_num = ""
    cur_art_title_lines: List[str] = []
    cur_art_body: List[Tuple[int, str]] = []
    cur_art_notes: List[str] = []
    cur_art_page_start = 1
    cur_art_page_end = 1

    # Режимы накопления многострочных блоков
    mode = "preamble"  # preamble | art_title | art_body | footnote | note_izpi | chapter_title | section_title
    current_note_buf: List[str] = []
    pending_next_article_notes: List[str] = []

    def flush_note_buf() -> None:
        nonlocal current_note_buf
        if not current_note_buf:
            return
        note_text = " ".join(current_note_buf).strip()
        current_note_buf = []
        if not note_text:
            return
        # Если это примечание ИЗПИ о следующей статье (например, «Статья 6-1 предусматривается исключить...»)
        body_without_hdr = re.sub(r"^Примечание\s+(?:ИЗПИ|РЦПИ)!?\s*", "", note_text, flags=re.IGNORECASE).strip()
        if NEXT_ARTICLE_NOTE_RE.match(body_without_hdr):
            # Проверяем, не относится ли оно к текущей статье (например, «Статью 43-1 предусматривается дополнить пунктом 5» внутри самой ст. 43-1)
            m_art = re.match(r"^(?:Статья|Статью)\s+(\d+(?:-\d+)?)", body_without_hdr, re.IGNORECASE)
            if in_article and m_art and m_art.group(1) == cur_art_num:
                cur_art_notes.append(note_text)
            else:
                pending_next_article_notes.append(note_text)
        else:
            if in_article:
                cur_art_notes.append(note_text)
            else:
                pending_next_article_notes.append(note_text)

    def flush_article() -> None:
        nonlocal in_article, cur_art_title_lines, cur_art_body, cur_art_notes
        if not in_article:
            return
        flush_note_buf()
        art_title = " ".join(cur_art_title_lines).strip()
        notes_joined = "\n\n".join(cur_art_notes).strip()
        full_body_text = "\n".join(l for _, l in cur_art_body).strip()
        is_excluded = bool(not full_body_text and EXCLUDED_ARTICLE_RE.search(notes_joined))
        has_deferred, deferred_warn = _detect_deferred_changes(notes_joined)
        clauses = _split_article_into_clauses(cur_art_body, cur_art_num)

        articles.append(
            ParsedArticle(
                section=cur_art_section,
                chapter=cur_art_chapter,
                article_num=cur_art_num,
                article_title=art_title,
                full_text=full_body_text,
                notes_history=notes_joined,
                has_deferred_changes=has_deferred,
                deferred_warning=deferred_warn,
                is_excluded=is_excluded,
                page_start=cur_art_page_start,
                page_end=cur_art_page_end,
                clauses=clauses,
            )
        )
        in_article = False
        cur_art_title_lines = []
        cur_art_body = []
        cur_art_notes = []

    def is_title_continuation(line: str) -> bool:
        """Определяет, продолжает ли строка заголовок статьи (а не начинается ли тело статьи)."""
        if not line:
            return False
        if CLAUSE_RE.match(line) or SUBCLAUSE_RE.match(line):
            return False
        if FOOTNOTE_START_RE.match(line) or NOTE_HEADER_RE.match(line):
            return False
        if CHAPTER_RE.match(line) or SECTION_RE.match(line) or ARTICLE_RE.match(line):
            return False
        # Если строка начинается с маленькой буквы — почти всегда продолжение заголовка
        if line[0].islower():
            return True
        # Если предыдущая строка заголовка закончилась на запятую, союз, предлог или тире
        if cur_art_title_lines:
            prev = cur_art_title_lines[-1]
            if re.search(r"(?:,|и|или|в|на|по|о|об|для|к|с|от|при|и \(или\)|–|-)$", prev):
                return True
        # Спецслучаи: заголовок продолжается со слова с заглавной («Республики Казахстан», «Министерства...», «ОБРАЗОВАНИЯ»)
        if re.match(r"^(?:Республики|Казахстан|Министерств|Правительств|Академии|Высшего)", line):
            return True
        return False

    for idx, (page_num, line) in enumerate(lines):
        # Пропускаем «ОБЩАЯ ЧАСТЬ» / «ОСОБЕННАЯ ЧАСТЬ» (сохраняем контекст, но не ломаем статью)
        if PART_RE.match(line):
            if in_article:
                flush_article()
            mode = "preamble"
            continue

        # Новый РАЗДЕЛ
        m_sec = SECTION_RE.match(line)
        if m_sec and not line.startswith(('"', "«")):
            if in_article:
                flush_article()
            current_section = f"РАЗДЕЛ {m_sec.group(1)}. {m_sec.group(2)}".strip()
            mode = "section_title"
            continue

        # Новая Глава
        m_chap = CHAPTER_RE.match(line)
        if m_chap and not line.startswith(('"', "«")):
            if in_article:
                flush_article()
            current_chapter = f"Глава {m_chap.group(1)}. {m_chap.group(2)}".strip()
            mode = "chapter_title"
            continue

        # Новая Статья (убеждаемся, что это не строка-сноска «Статья 68 с изменениями...» и не цитата)
        m_art = ARTICLE_RE.match(line)
        if m_art and not line.startswith(('"', "«")) and not FOOTNOTE_START_RE.match(line):
            if in_article:
                flush_article()
            else:
                flush_note_buf()
            in_article = True
            cur_art_section = current_section
            cur_art_chapter = current_chapter
            cur_art_num = m_art.group(1)
            cur_art_title_lines = [m_art.group(2)] if m_art.group(2) else []
            cur_art_body = []
            cur_art_notes = list(pending_next_article_notes)
            pending_next_article_notes = []
            cur_art_page_start = page_num
            cur_art_page_end = page_num
            mode = "art_title"
            continue

        # Продолжение заголовка РАЗДЕЛА или Главы
        if mode == "section_title":
            if (
                not NOTE_HEADER_RE.match(line)
                and not FOOTNOTE_START_RE.match(line)
                and (line.isupper() or line[0].islower())
            ):
                current_section = f"{current_section} {line}".strip()
                continue
            else:
                mode = "preamble"

        if mode == "chapter_title":
            if (
                not NOTE_HEADER_RE.match(line)
                and not FOOTNOTE_START_RE.match(line)
                and not line.startswith("Президент")
                and (line.isupper() or line[0].islower() or len(current_chapter) < 120)
                and not CLAUSE_RE.match(line)
            ):
                # Не приклеиваем обычный текст, если строка длинная с точкой в конце и не капсом
                if line.isupper() or line[0].islower():
                    current_chapter = f"{current_chapter} {line}".strip()
                    continue
            mode = "preamble"

        # Начало Примечания ИЗПИ / РЦПИ
        if NOTE_HEADER_RE.match(line):
            flush_note_buf()
            current_note_buf = [line]
            mode = "note_izpi"
            if in_article:
                cur_art_page_end = page_num
            continue

        # Начало Сноски
        if FOOTNOTE_START_RE.match(line):
            flush_note_buf()
            current_note_buf = [line]
            mode = "footnote"
            if in_article:
                cur_art_page_end = page_num
            continue

        # Если мы внутри Сноски — собираем до начала нового пункта/подпункта/статьи/примечания
        if mode == "footnote":
            if in_article:
                cur_art_page_end = page_num
            # Сноска заканчивается, если началась новая структура (пункт, подпункт, обычный текст после закрывающейся точки сноски)
            # В Әділет сноска на заголовок статьи (сразу после заголовка) заканчивается точкой «опубликования).» или «с DD.MM.YYYY).»
            prev_joined = " ".join(current_note_buf)
            ended_with_period = bool(re.search(r"(?:опубликования\)\.|ст\.\s*\d+\)\.|с\s+\d{2}\.\d{2}\.\d{4}\)\.|исключен[ао]?\.)$", prev_joined))
            if ended_with_period and (
                CLAUSE_RE.match(line)
                or SUBCLAUSE_RE.match(line)
                or (in_article and not line.startswith(("от ", "Законом", "вводится", "и ", "с изменени", "в редакции")))
            ):
                flush_note_buf()
                if in_article:
                    mode = "art_body"
                    cur_art_body.append((page_num, line))
                else:
                    mode = "preamble"
                continue
            current_note_buf.append(line)
            continue

        # Если мы внутри Примечания ИЗПИ/РЦПИ
        if mode == "note_izpi":
            if in_article:
                cur_art_page_end = page_num
            prev_joined = " ".join(current_note_buf)
            # Примечание ИЗПИ обычно состоит из заголовка «Примечание ИЗПИ!» и 1 абзаца, заканчивающегося точкой
            has_body = len(current_note_buf) > 1 or not re.match(r"^Примечание\s+(?:ИЗПИ|РЦПИ)!?\s*$", current_note_buf[0], re.IGNORECASE)
            if has_body and prev_joined.endswith(".") and (
                CLAUSE_RE.match(line)
                or SUBCLAUSE_RE.match(line)
                or not line[0].islower()
            ):
                # Проверяем, не является ли следующая строка частью того же примечания (например, «Вводится в действие...»)
                if not re.match(r"^(?:Вводится|Действие|Подпункт|Пункт|Часть|Статья|Статью|В\s+пункт|В\s+подпункт|В\s+часть|В\s+статью|Главу)", line):
                    flush_note_buf()
                    if in_article:
                        mode = "art_body"
                        cur_art_body.append((page_num, line))
                    else:
                        mode = "preamble"
                    continue
            current_note_buf.append(line)
            continue

        # Если мы в заголовке статьи
        if mode == "art_title" and in_article:
            cur_art_page_end = page_num
            if is_title_continuation(line):
                cur_art_title_lines.append(line)
                continue
            else:
                mode = "art_body"
                cur_art_body.append((page_num, line))
                continue

        # Обычное тело статьи
        if in_article:
            # Конец документа «Президент Республики Казахстан»
            if line in ("Президент", "Республики Казахстан") or line.startswith("Республики Казахстан Н."):
                flush_article()
                mode = "preamble"
                continue
            cur_art_page_end = page_num
            cur_art_body.append((page_num, line))

    if in_article:
        flush_article()

    # Fallback для приказов / положений без слова «Статья» (если это DOCX/PDF приказа МНВО с пунктами 1., 2., 3.)
    if not articles and lines:
        articles = _parse_non_article_act(lines, total_pages)

    return ParsedAct(
        title=title,
        short_name=short_name,
        doc_type=doc_type,
        source_filename=file_path.name,
        total_pages=total_pages,
        articles=articles,
    )


def _parse_non_article_act(lines: List[Tuple[int, str]], total_pages: int) -> List[ParsedArticle]:
    """Парсит приказы и правила без «Статья N», разбивая по главам или крупным пунктам."""
    articles: List[ParsedArticle] = []
    current_chapter = "Основные положения"
    buf: List[Tuple[int, str]] = []
    block_idx = 1

    def flush_block() -> None:
        nonlocal buf, block_idx
        if not buf:
            return
        full_text = "\n".join(l for _, l in buf).strip()
        clauses = _split_article_into_clauses(buf, str(block_idx))
        articles.append(
            ParsedArticle(
                section="",
                chapter=current_chapter,
                article_num=str(block_idx),
                article_title=current_chapter,
                full_text=full_text,
                notes_history="",
                has_deferred_changes=False,
                deferred_warning="",
                is_excluded=False,
                page_start=buf[0][0],
                page_end=buf[-1][0],
                clauses=clauses,
            )
        )
        block_idx += 1
        buf = []

    for page_num, line in lines:
        m_chap = CHAPTER_RE.match(line)
        if m_chap:
            flush_block()
            current_chapter = f"Глава {m_chap.group(1)}. {m_chap.group(2)}".strip()
            continue
        buf.append((page_num, line))

    flush_block()
    return articles


def save_parsed_act_to_db(parsed: ParsedAct) -> dict:
    """Сохраняет разобранный акт, статьи и пункты в SQLite. При повторной загрузке обновляет акт."""
    init_db()
    conn = get_connection()
    try:
        cur = conn.cursor()
        # Если акт с таким файлом уже есть — удаляем и перезаписываем (CASCADE удалит статьи и пункты)
        cur.execute("DELETE FROM acts WHERE source_filename = ?", (parsed.source_filename,))

        total_clauses = sum(len(a.clauses) for a in parsed.articles)
        cur.execute(
            """
            INSERT INTO acts (title, short_name, doc_type, source_filename, total_pages, articles_count, clauses_count)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                parsed.title,
                parsed.short_name,
                parsed.doc_type,
                parsed.source_filename,
                parsed.total_pages,
                len(parsed.articles),
                total_clauses,
            ),
        )
        act_id = cur.lastrowid

        for art in parsed.articles:
            cur.execute(
                """
                INSERT INTO articles (
                    act_id, section, chapter, article_num, article_title,
                    full_text, notes_history, has_deferred_changes, deferred_warning,
                    is_excluded, page_start, page_end
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    act_id,
                    art.section,
                    art.chapter,
                    art.article_num,
                    art.article_title,
                    art.full_text,
                    art.notes_history,
                    1 if art.has_deferred_changes else 0,
                    art.deferred_warning,
                    1 if art.is_excluded else 0,
                    art.page_start,
                    art.page_end,
                ),
            )
            article_id = cur.lastrowid

            for cl in art.clauses:
                cur.execute(
                    """
                    INSERT INTO clauses (article_id, act_id, clause_num, text, page_num)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (article_id, act_id, cl.clause_num, cl.text, cl.page_num),
                )

        conn.commit()
        return {
            "act_id": act_id,
            "title": parsed.title,
            "short_name": parsed.short_name,
            "articles_count": len(parsed.articles),
            "clauses_count": total_clauses,
            "deferred_count": sum(1 for a in parsed.articles if a.has_deferred_changes),
            "excluded_count": sum(1 for a in parsed.articles if a.is_excluded),
        }
    finally:
        conn.close()


def analyze_article_numbering(articles: List[ParsedArticle]) -> dict:
    """Анализирует нумерацию статей: найдено, максимальный базовый номер, пропущенные базовые номера."""
    base_nums = set()
    dashed_nums = []
    for a in articles:
        if "-" in a.article_num:
            dashed_nums.append(a.article_num)
            base_part = a.article_num.split("-")[0]
            if base_part.isdigit():
                base_nums.add(int(base_part))
        elif a.article_num.isdigit():
            base_nums.add(int(a.article_num))

    if not base_nums:
        return {"total": len(articles), "max_base": 0, "missing_base": [], "dashed": dashed_nums}

    max_base = max(base_nums)
    missing = [n for n in range(1, max_base + 1) if n not in base_nums]
    return {
        "total": len(articles),
        "unique_base": len(base_nums),
        "max_base": max_base,
        "missing_base": missing,
        "dashed_count": len(dashed_nums),
        "dashed_sample": dashed_nums[:15],
    }
