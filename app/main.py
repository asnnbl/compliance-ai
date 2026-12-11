from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import List, Optional, Tuple

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.checker import prepare_masked_preview, run_compliance_check
from app.config import BASE_DIR, LAWS_DIR, UPLOADS_DIR
from app.db import get_connection, init_db
from app.doc_reader import extract_text_from_bytes
from app.exporter import export_check_to_docx
from app.llm_client import llm_client
from app.parser import parse_law_file, save_parsed_act_to_db
from app.search import search_engine

STATIC_DIR = BASE_DIR / "static"

app = FastAPI(
    title="Shakarim Compliance AI",
    description="Веб-сервис проверки университетских документов на соответствие законодательству РК",
    version="1.0.0",
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.on_event("startup")
def on_startup() -> None:
    init_db()
    # Загружаем индекс, если законы уже разобраны
    conn = get_connection()
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM acts").fetchone()[0]
    finally:
        conn.close()
    if cnt == 0 and LAWS_DIR.exists():
        for pdf in sorted(LAWS_DIR.glob("*.pdf")):
            parsed = parse_law_file(pdf, doc_type="law")
            save_parsed_act_to_db(parsed)
    # Фоновая прогревка поискового индекса, чтобы сервер стартовал мгновенно
    threading.Thread(target=search_engine.ensure_ready, daemon=True).start()


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/health")
def health() -> dict:
    conn = get_connection()
    try:
        acts_cnt = conn.execute("SELECT COUNT(*) FROM acts").fetchone()[0]
        arts_cnt = conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
        clauses_cnt = conn.execute("SELECT COUNT(*) FROM clauses").fetchone()[0]
    finally:
        conn.close()
    return {
        "status": "ok",
        "acts_count": acts_cnt,
        "articles_count": arts_cnt,
        "clauses_count": clauses_cnt,
        "llm": llm_client.get_status(),
    }


async def _collect_documents(
    files: Optional[List[UploadFile]],
    pasted_text: Optional[str],
    pasted_title: Optional[str],
) -> List[Tuple[str, str]]:
    docs: List[Tuple[str, str]] = []
    if files:
        for f in files:
            if not f.filename:
                continue
            raw = await f.read()
            if not raw:
                continue
            text = extract_text_from_bytes(f.filename, raw)
            if text.strip():
                docs.append((f.filename, text))
    if pasted_text and pasted_text.strip():
        name = (pasted_title or "").strip() or "Вставленный текст"
        docs.append((name, pasted_text.strip()))
    if not docs:
        raise HTTPException(status_code=400, detail="Загрузите хотя бы один файл (DOCX/PDF) или вставьте текст документа.")
    return docs


@app.post("/api/checks/preview")
async def preview_masking(
    files: Optional[List[UploadFile]] = File(default=None),
    pasted_text: Optional[str] = Form(default=None),
    pasted_title: Optional[str] = Form(default=None),
) -> dict:
    """Предпросмотр маскирования ПДн: показывает пользователю, что именно будет отправлено в ИИ."""
    try:
        docs = await _collect_documents(files, pasted_text, pasted_title)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return prepare_masked_preview(docs)


@app.post("/api/checks")
async def create_check(
    files: Optional[List[UploadFile]] = File(default=None),
    pasted_text: Optional[str] = Form(default=None),
    pasted_title: Optional[str] = Form(default=None),
) -> dict:
    """Создаёт проверку и запускает её в фоновом потоке."""
    try:
        docs = await _collect_documents(files, pasted_text, pasted_title)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    doc_names = [name for name, _ in docs]
    title = doc_names[0] if len(doc_names) == 1 else f"Пакет из {len(doc_names)} документов: {', '.join(doc_names[:3])}"

    conn = get_connection()
    try:
        cur = conn.execute(
            """
            INSERT INTO checks (title, doc_names_json, status, progress, progress_message)
            VALUES (?, ?, 'pending', 0, 'Подготовка к проверке...')
            """,
            (title, json.dumps(doc_names, ensure_ascii=False)),
        )
        check_id = cur.lastrowid
        conn.commit()
    finally:
        conn.close()

    threading.Thread(
        target=run_compliance_check,
        args=(check_id, docs),
        daemon=True,
    ).start()

    return {"check_id": check_id, "title": title, "status": "pending"}


@app.get("/api/checks")
def list_checks(limit: int = Query(default=20, ge=1, le=100)) -> List[dict]:
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, title, doc_names_json, status, progress, progress_message,
                   summary_json, created_at, completed_at
            FROM checks
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        result = []
        for r in rows:
            result.append(
                {
                    "id": r["id"],
                    "title": r["title"],
                    "doc_names": json.loads(r["doc_names_json"] or "[]"),
                    "status": r["status"],
                    "progress": r["progress"],
                    "progress_message": r["progress_message"],
                    "summary": json.loads(r["summary_json"] or "{}"),
                    "created_at": r["created_at"],
                    "completed_at": r["completed_at"],
                }
            )
        return result
    finally:
        conn.close()


@app.get("/api/checks/{check_id}")
def get_check(check_id: int) -> dict:
    conn = get_connection()
    try:
        r = conn.execute("SELECT * FROM checks WHERE id = ?", (check_id,)).fetchone()
        if not r:
            raise HTTPException(status_code=404, detail="Проверка не найдена")

        findings = conn.execute(
            """
            SELECT * FROM findings
            WHERE check_id = ?
            ORDER BY CASE risk_level WHEN 'высокий' THEN 1 WHEN 'средний' THEN 2 WHEN 'низкий' THEN 3 ELSE 4 END, id
            """,
            (check_id,),
        ).fetchall()

        return {
            "id": r["id"],
            "title": r["title"],
            "doc_names": json.loads(r["doc_names_json"] or "[]"),
            "status": r["status"],
            "progress": r["progress"],
            "progress_message": r["progress_message"],
            "masked_preview": json.loads(r["masked_preview_json"] or "[]"),
            "pii_stats": json.loads(r["pii_stats_json"] or "{}"),
            "summary": json.loads(r["summary_json"] or "{}"),
            "error_message": r["error_message"],
            "created_at": r["created_at"],
            "completed_at": r["completed_at"],
            "findings": [dict(f) for f in findings],
        }
    finally:
        conn.close()


class DecisionPayload(BaseModel):
    decision: str  # accepted | rejected | pending


@app.patch("/api/findings/{finding_id}")
def update_finding_decision(finding_id: int, payload: DecisionPayload) -> dict:
    if payload.decision not in ("accepted", "rejected", "pending"):
        raise HTTPException(status_code=400, detail="Допустимые статусы: accepted, rejected, pending")
    conn = get_connection()
    try:
        cur = conn.execute(
            "UPDATE findings SET decision = ? WHERE id = ?",
            (payload.decision, finding_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Замечание не найдено")
        conn.commit()
        return {"id": finding_id, "decision": payload.decision}
    finally:
        conn.close()


@app.get("/api/checks/{check_id}/export")
def export_check_docx(
    check_id: int,
    include_rejected: bool = Query(default=False),
) -> Response:
    try:
        data = export_check_to_docx(check_id, include_rejected=include_rejected)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    filename = f"compliance_report_{check_id}.docx"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# База законов (просмотр актов, статей, добавление новых PDF/DOCX)
# ---------------------------------------------------------------------------

@app.get("/api/acts")
def list_acts() -> List[dict]:
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT a.*,
                   (SELECT COUNT(*) FROM articles ar WHERE ar.act_id = a.id AND ar.has_deferred_changes = 1) AS deferred_count,
                   (SELECT COUNT(*) FROM articles ar WHERE ar.act_id = a.id AND ar.is_excluded = 1) AS excluded_count
            FROM acts a
            ORDER BY a.id
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


@app.get("/api/acts/{act_id}/articles")
def list_act_articles(
    act_id: int,
    q: Optional[str] = Query(default=None),
) -> List[dict]:
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT id, act_id, section, chapter, article_num, article_title,
                   has_deferred_changes, deferred_warning, is_excluded, page_start, page_end, full_text
            FROM articles
            WHERE act_id = ?
            ORDER BY id
            """,
            (act_id,),
        ).fetchall()
        if q and q.strip():
            ql = q.strip().lower()
            filtered = []
            for r in rows:
                if (
                    ql in (r["article_num"] or "").lower()
                    or ql in (r["article_title"] or "").lower()
                    or ql in (r["full_text"] or "").lower()
                ):
                    d = dict(r)
                    d.pop("full_text", None)
                    filtered.append(d)
            return filtered
        res = []
        for r in rows:
            d = dict(r)
            d.pop("full_text", None)
            res.append(d)
        return res
    finally:
        conn.close()


@app.get("/api/articles/{article_id}")
def get_article(article_id: int) -> dict:
    conn = get_connection()
    try:
        row = conn.execute(
            """
            SELECT a.*, act.title AS act_title, act.short_name AS act_short_name
            FROM articles a
            JOIN acts act ON act.id = a.act_id
            WHERE a.id = ?
            """,
            (article_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Статья не найдена")
        return dict(row)
    finally:
        conn.close()


@app.post("/api/acts/upload")
async def upload_act(
    file: UploadFile = File(...),
    doc_type: str = Form(default="order"),
) -> dict:
    """Добавляет новый PDF или DOCX (например, приказ МНВО РК) в базу законов и доиндексирует поиск."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="Файл не выбран")
    suffix = Path(file.filename).suffix.lower()
    if suffix not in (".pdf", ".docx"):
        raise HTTPException(status_code=400, detail="Поддерживаются только файлы PDF и DOCX.")

    safe_name = Path(file.filename).name
    dest_path = UPLOADS_DIR / safe_name
    content = await file.read()
    dest_path.write_bytes(content)

    try:
        parsed = parse_law_file(dest_path, doc_type=doc_type)
        stats = save_parsed_act_to_db(parsed)
        indexed = search_engine.index_missing_clauses()
        search_engine.reload_index()
        return {
            "status": "ok",
            **stats,
            "newly_indexed_clauses": indexed,
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Ошибка разбора файла: {exc}")
