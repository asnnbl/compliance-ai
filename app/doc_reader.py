from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List

import pymupdf
from docx import Document as DocxDocument

CLAUSE_NUM_RE = re.compile(
    r"^(?:(?:Пункт|п\.?|Раздел|Глава|Статья)\s+)?(\d+(?:\.\d+)*(?:-\d+)?)[.)]?\s+(.+)$",
    re.IGNORECASE,
)


@dataclass
class DocClause:
    doc_name: str
    clause_num: str
    text: str


def extract_text_from_bytes(filename: str, content: bytes) -> str:
    """Извлекает текст из загруженного DOCX, PDF или TXT."""
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        doc = pymupdf.open(stream=content, filetype="pdf")
        try:
            parts = [page.get_text("text") for page in doc]
            return "\n".join(parts)
        finally:
            doc.close()
    elif suffix == ".docx":
        import io
        doc = DocxDocument(io.BytesIO(content))
        parts: List[str] = []
        for p in doc.paragraphs:
            if p.text.strip():
                parts.append(p.text.strip())
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    parts.append(row_text)
        return "\n".join(parts)
    elif suffix in (".txt", ".md"):
        for enc in ("utf-8", "cp1251", "utf-16"):
            try:
                return content.decode(enc)
            except UnicodeDecodeError:
                continue
        return content.decode("utf-8", errors="replace")
    else:
        raise ValueError(f"Неподдерживаемый формат файла: {suffix}. Допустимы DOCX, PDF, TXT.")


def split_document_into_clauses(doc_name: str, text: str) -> List[DocClause]:
    """Разбивает проверяемый документ на смысловые пункты (сохраняя нумерацию вида 1.1, 2.3, п. 5)."""
    raw_lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not raw_lines:
        return []

    clauses: List[DocClause] = []
    cur_num: str | None = None
    cur_buf: List[str] = []
    para_counter = 0

    def flush() -> None:
        nonlocal cur_num, cur_buf, para_counter
        if not cur_buf:
            return
        joined = " ".join(cur_buf).strip()
        if len(joined) < 12:
            # Слишком короткие заголовки/подписи пропускаем как самостоятельные пункты,
            # но если это единственный текст — оставляем
            cur_buf = []
            cur_num = None
            return
        if cur_num is None:
            para_counter += 1
            num_label = f"Абзац {para_counter}"
        else:
            num_label = cur_num
        clauses.append(DocClause(doc_name=doc_name, clause_num=num_label, text=joined))
        cur_buf = []
        cur_num = None

    for line in raw_lines:
        m = CLAUSE_NUM_RE.match(line)
        if m:
            flush()
            cur_num = m.group(1)
            cur_buf = [line]
        else:
            # Если уже есть накопленный пункт и текущая строка выглядит как новый абзац (большой текст)
            if cur_buf and cur_num is None and len(" ".join(cur_buf)) > 250:
                flush()
            cur_buf.append(line)

    flush()

    # Если всё отфильтровалось (очень короткий документ), вернём целиком
    if not clauses and raw_lines:
        clauses.append(DocClause(doc_name=doc_name, clause_num="1", text=" ".join(raw_lines)))

    return clauses
