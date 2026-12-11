from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from app.db import get_connection


def _normalize_for_match(text: str) -> str:
    """Нормализует текст для строгой сверки цитаты (пробелы, тире, кавычки, ё/е)."""
    s = (text or "").lower().replace("ё", "е")
    s = s.replace("«", '"').replace("»", '"').replace("„", '"').replace("“", '"').replace("”", '"')
    s = re.sub(r"[–—−]", "-", s)
    # Убираем кавычки в начале/конце и лишнюю пунктуацию вокруг пробелов
    s = re.sub(r"\s+", " ", s).strip().strip('"').strip("'").strip()
    return s


def _strip_punct(text: str) -> str:
    s = _normalize_for_match(text)
    s = re.sub(r"[^\w\s-]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


@dataclass
class QuoteVerificationResult:
    verified: bool
    verification_note: str
    act_id: Optional[int] = None
    article_id: Optional[int] = None
    act_name: str = ""
    article_num: str = ""
    deferred_warning: str = ""


def verify_quote_against_db(
    act_name: str,
    article_num: str,
    quote: str,
) -> QuoteVerificationResult:
    """
    Программная (без ИИ) сверка дословной цитаты с базой SQLite.
    Если цитата не найдена в базе — помечает «не подтверждено, проверить юристу».
    """
    clean_quote = (quote or "").strip()
    if len(clean_quote) < 10:
        return QuoteVerificationResult(
            verified=False,
            verification_note="не подтверждено, проверить юристу (цитата отсутствует или слишком короткая)",
            act_name=act_name,
            article_num=article_num,
        )

    norm_art = re.sub(r"(?i)^(?:ст\.?|статья)\s*", "", (article_num or "").strip()).rstrip(".")
    norm_quote = _normalize_for_match(clean_quote)
    stripped_quote = _strip_punct(clean_quote)

    conn = get_connection()
    try:
        candidates = []
        if norm_art:
            rows = conn.execute(
                """
                SELECT a.id AS article_id, a.act_id, a.article_num, a.full_text,
                       a.has_deferred_changes, a.deferred_warning, act.short_name
                FROM articles a
                JOIN acts act ON act.id = a.act_id
                WHERE a.article_num = ? AND a.is_excluded = 0
                """,
                (norm_art,),
            ).fetchall()

            # Сортируем так, чтобы совпавший по названию акт был первым
            act_low = (act_name or "").lower()
            rows = sorted(
                rows,
                key=lambda r: 0 if (act_low and (act_low in r["short_name"].lower() or r["short_name"].lower() in act_low)) else 1,
            )
            candidates.extend(rows)

        # Проверяем прямое вхождение в найденных статьях-кандидатах
        for r in candidates:
            full_norm = _normalize_for_match(r["full_text"])
            if norm_quote in full_norm:
                return QuoteVerificationResult(
                    verified=True,
                    verification_note="подтверждено по базе",
                    act_id=r["act_id"],
                    article_id=r["article_id"],
                    act_name=r["short_name"],
                    article_num=r["article_num"],
                    deferred_warning=r["deferred_warning"] if r["has_deferred_changes"] else "",
                )
            if len(stripped_quote) >= 15 and stripped_quote in _strip_punct(r["full_text"]):
                return QuoteVerificationResult(
                    verified=True,
                    verification_note="подтверждено по базе",
                    act_id=r["act_id"],
                    article_id=r["article_id"],
                    act_name=r["short_name"],
                    article_num=r["article_num"],
                    deferred_warning=r["deferred_warning"] if r["has_deferred_changes"] else "",
                )

        # Попробуем также проверить, если цитата разбита троеточием «...» на две дословные части
        if "..." in norm_quote or "…" in norm_quote:
            parts = [p.strip() for p in re.split(r"\.\.\.|…", norm_quote) if len(p.strip()) >= 12]
            if parts:
                for r in candidates:
                    full_stripped = _strip_punct(r["full_text"])
                    if all(_strip_punct(p) in full_stripped for p in parts):
                        return QuoteVerificationResult(
                            verified=True,
                            verification_note="подтверждено по базе",
                            act_id=r["act_id"],
                            article_id=r["article_id"],
                            act_name=r["short_name"],
                            article_num=r["article_num"],
                            deferred_warning=r["deferred_warning"] if r["has_deferred_changes"] else "",
                        )

        # Если статья найдена, но цитата не совпала — привязываем article_id для клика, но verified=False!
        first_cand = candidates[0] if candidates else None
        return QuoteVerificationResult(
            verified=False,
            verification_note="не подтверждено, проверить юристу",
            act_id=first_cand["act_id"] if first_cand else None,
            article_id=first_cand["article_id"] if first_cand else None,
            act_name=first_cand["short_name"] if first_cand else act_name,
            article_num=first_cand["article_num"] if first_cand else norm_art,
            deferred_warning=(first_cand["deferred_warning"] if (first_cand and first_cand["has_deferred_changes"]) else ""),
        )
    finally:
        conn.close()
