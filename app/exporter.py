from __future__ import annotations

import datetime
import io
from typing import List

from docx import Document as DocxDocument
from docx.shared import Pt, RGBColor

from app.db import get_connection


RISK_COLORS = {
    "высокий": RGBColor(0xB9, 0x1C, 0x1C),
    "средний": RGBColor(0xB4, 0x53, 0x09),
    "низкий": RGBColor(0x1D, 0x4E, 0xD8),
}

DECISION_LABELS = {
    "accepted": "Принято",
    "rejected": "Отклонено",
    "pending": "На рассмотрении",
}


def export_check_to_docx(check_id: int, include_rejected: bool = False) -> bytes:
    """Формирует отчёт о проверке в формате DOCX."""
    conn = get_connection()
    try:
        check = conn.execute("SELECT * FROM checks WHERE id = ?", (check_id,)).fetchone()
        if not check:
            raise ValueError(f"Проверка #{check_id} не найдена")

        query = "SELECT * FROM findings WHERE check_id = ?"
        params: List = [check_id]
        if not include_rejected:
            query += " AND decision != 'rejected'"
        query += " ORDER BY CASE risk_level WHEN 'высокий' THEN 1 WHEN 'средний' THEN 2 WHEN 'низкий' THEN 3 ELSE 4 END, id"
        findings = conn.execute(query, params).fetchall()
    finally:
        conn.close()

    doc = DocxDocument()

    # Заголовок
    heading = doc.add_heading("Отчёт о правовой проверке — Shakarim Compliance AI", level=1)
    p_meta = doc.add_paragraph()
    p_meta.add_run(f"Проверка №{check['id']}: ").bold = True
    p_meta.add_run(f"{check['title']}\n")
    p_meta.add_run("Дата формирования: ").bold = True
    p_meta.add_run(datetime.datetime.now().strftime("%d.%m.%Y %H:%M"))

    # Обязательный дисклеймер
    p_warn = doc.add_paragraph()
    r_warn = p_warn.add_run(
        "ВНИМАНИЕ: Выводы ИИ требуют проверки юристом. Итоговое правовое решение принимает уполномоченный специалист университета."
    )
    r_warn.bold = True
    r_warn.font.color.rgb = RGBColor(0x99, 0x1B, 0x1B)

    # Сводка
    total = len(findings)
    high_cnt = sum(1 for f in findings if f["risk_level"] == "высокий")
    med_cnt = sum(1 for f in findings if f["risk_level"] == "средний")
    low_cnt = sum(1 for f in findings if f["risk_level"] == "низкий")
    unver_cnt = sum(1 for f in findings if f["finding_type"] == "law_violation" and not f["quote_verified"])

    doc.add_heading("Сводная статистика", level=2)
    doc.add_paragraph(
        f"Всего замечаний в отчёте: {total} "
        f"(высокий риск: {high_cnt}, средний риск: {med_cnt}, низкий риск: {low_cnt}; "
        f"неподтверждённых цитат: {unver_cnt})."
    )

    if not findings:
        doc.add_paragraph("Замечаний для включения в отчёт нет.")
    else:
        doc.add_heading("Таблица замечаний", level=2)
        table = doc.add_table(rows=1, cols=7)
        table.style = "Table Grid"
        headers = [
            "Документ / Пункт",
            "Риск",
            "Акт и статья",
            "Дословная цитата и верификация",
            "Объяснение",
            "Предлагаемая редакция",
            "Статус",
        ]
        hdr_cells = table.rows[0].cells
        for i, h in enumerate(headers):
            hdr_cells[i].text = h
            for run in hdr_cells[i].paragraphs[0].runs:
                run.bold = True
                run.font.size = Pt(9)

        for f in findings:
            row = table.add_row().cells
            row[0].text = f"{f['doc_name']}\nп. {f['doc_clause']}"

            p_risk = row[1].paragraphs[0]
            r_risk = p_risk.add_run(f["risk_level"].upper())
            r_risk.bold = True
            if f["risk_level"] in RISK_COLORS:
                r_risk.font.color.rgb = RISK_COLORS[f["risk_level"]]

            art_info = f"{f['act_name']}"
            if f["article_num"]:
                art_info += f", ст. {f['article_num']}"
            if f["clause_ref"]:
                art_info += f" (п. {f['clause_ref']})"
            if f["deferred_warning"]:
                art_info += f"\n[!] Отложенные правки: {f['deferred_warning']}"
            row[2].text = art_info

            quote_txt = f["quote"] or "—"
            if f["verification_note"]:
                quote_txt += f"\n[{f['verification_note']}]"
            row[3].text = quote_txt

            row[4].text = f["explanation"] or "—"
            row[5].text = f["suggested_revision"] or "—"
            row[6].text = DECISION_LABELS.get(f["decision"], f["decision"])

            for cell in row:
                for p in cell.paragraphs:
                    for run in p.runs:
                        run.font.size = Pt(8.5)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
