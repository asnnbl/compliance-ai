from __future__ import annotations

import re
import threading
from functools import lru_cache
from typing import Dict, List, Optional

import numpy as np
import pymorphy3
from fastembed import TextEmbedding
from rank_bm25 import BM25Okapi

from app.config import EMBEDDING_MODEL_NAME
from app.db import get_connection

TOKEN_RE = re.compile(r"[а-яёәғқңөұүһіa-z0-9]+(?:-[0-9]+)?", re.IGNORECASE)
EXPLICIT_ART_RE = re.compile(r"(?:ст\.|стать[яеиюй])\s*(\d+(?:-\d+)?)", re.IGNORECASE)

RU_STOPWORDS = {
    "и", "в", "во", "не", "что", "он", "на", "я", "с", "со", "как", "а", "то",
    "все", "она", "так", "его", "но", "да", "ты", "к", "у", "же", "вы", "за",
    "бы", "по", "только", "ее", "мне", "было", "вот", "от", "меня", "еще", "нет",
    "о", "из", "ему", "теперь", "когда", "даже", "ну", "вдруг", "ли", "если",
    "уже", "или", "ни", "быть", "был", "него", "до", "вас", "нибудь", "опять",
    "уж", "вам", "ведь", "там", "потом", "себя", "ничего", "ей", "может", "они",
    "тут", "где", "есть", "надо", "ней", "для", "мы", "тебя", "их", "чем", "была",
    "сам", "чтоб", "без", "будто", "чего", "раз", "тоже", "себе", "под", "будет",
    "ж", "тогда", "кто", "этот", "того", "потому", "этого", "какой", "совсем",
    "ним", "здесь", "этом", "один", "почти", "мой", "тем", "чтобы", "нее", "сейчас",
    "были", "куда", "зачем", "всех", "никогда", "можно", "при", "наконец", "два",
    "об", "другой", "хоть", "после", "над", "больше", "тот", "через", "эти", "нас",
    "про", "всего", "них", "какая", "много", "разве", "три", "эту", "моя", "впрочем",
    "хорошо", "свою", "этой", "перед", "иногда", "лучше", "чуть", "том", "нельзя",
    "такой", "им", "более", "всегда", "конечно", "всю", "между", "настоящего",
    "настоящей", "настоящим", "кодекса", "закона", "республики", "казахстан",
}

_morph = pymorphy3.MorphAnalyzer()


@lru_cache(maxsize=60000)
def _lemmatize_word(word: str) -> str:
    if not word or word[0].isdigit():
        return word
    parsed = _morph.parse(word)
    if parsed:
        return parsed[0].normal_form
    return word


def lemmatize_text(text: str) -> List[str]:
    tokens = TOKEN_RE.findall(text.lower().replace("ё", "е"))
    lemmas: List[str] = []
    for tok in tokens:
        if len(tok) < 2 and not tok.isdigit():
            continue
        if tok in RU_STOPWORDS:
            continue
        lemma = _lemmatize_word(tok)
        if lemma not in RU_STOPWORDS:
            lemmas.append(lemma)
    return lemmas


class HybridSearchEngine:
    """Гибридный поиск норм: BM25 с русской морфологией + семантические эмбеддинги (RRF)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._embedder: Optional[TextEmbedding] = None
        self._items: List[dict] = []
        self._bm25: Optional[BM25Okapi] = None
        self._embeddings: Optional[np.ndarray] = None
        self._loaded = False

    def _get_embedder(self) -> TextEmbedding:
        if self._embedder is None:
            self._embedder = TextEmbedding(model_name=EMBEDDING_MODEL_NAME)
        return self._embedder

    def index_missing_clauses(self, batch_size: int = 64) -> int:
        """Вычисляет леммы и эмбеддинги для всех пунктов в SQLite, у которых они ещё не заполнены."""
        conn = get_connection()
        try:
            rows = conn.execute(
                """
                SELECT c.id, c.text, a.article_num, a.article_title, act.short_name
                FROM clauses c
                JOIN articles a ON a.id = c.article_id
                JOIN acts act ON act.id = c.act_id
                WHERE c.lemmas = '' OR c.embedding IS NULL
                ORDER BY c.id
                """
            ).fetchall()

            if not rows:
                return 0

            embedder = self._get_embedder()
            total_updated = 0

            for start in range(0, len(rows), batch_size):
                batch = rows[start : start + batch_size]
                passages: List[str] = []
                lemmas_list: List[str] = []

                for r in batch:
                    combined = f"{r['short_name']}. Статья {r['article_num']}. {r['article_title']}. {r['text']}"
                    lemmas_list.append(" ".join(lemmatize_text(combined)))
                    prefix = "passage: " if "e5" in EMBEDDING_MODEL_NAME.lower() else ""
                    passages.append(f"{prefix}{combined[:1500]}")

                vecs = list(embedder.embed(passages))
                updates = []
                for r, lem_str, vec in zip(batch, lemmas_list, vecs):
                    arr = np.asarray(vec, dtype=np.float32)
                    norm = np.linalg.norm(arr)
                    if norm > 0:
                        arr = arr / norm
                    updates.append((lem_str, arr.tobytes(), r["id"]))

                conn.executemany(
                    "UPDATE clauses SET lemmas = ?, embedding = ? WHERE id = ?",
                    updates,
                )
                conn.commit()
                total_updated += len(updates)

            return total_updated
        finally:
            conn.close()

    def reload_index(self) -> int:
        """Загружает все проиндексированные пункты из SQLite в память для быстрого поиска."""
        with self._lock:
            conn = get_connection()
            try:
                rows = conn.execute(
                    """
                    SELECT
                        c.id AS clause_id,
                        c.article_id,
                        c.act_id,
                        c.clause_num,
                        c.text,
                        c.page_num,
                        c.lemmas,
                        c.embedding,
                        a.article_num,
                        a.article_title,
                        a.section,
                        a.chapter,
                        a.has_deferred_changes,
                        a.deferred_warning,
                        a.is_excluded,
                        act.short_name AS act_name
                    FROM clauses c
                    JOIN articles a ON a.id = c.article_id
                    JOIN acts act ON act.id = c.act_id
                    WHERE a.is_excluded = 0
                    ORDER BY c.id
                    """
                ).fetchall()
            finally:
                conn.close()

            self._items = []
            tokenized_corpus: List[List[str]] = []
            vectors: List[np.ndarray] = []

            for r in rows:
                lem_tokens = r["lemmas"].split() if r["lemmas"] else lemmatize_text(r["text"])
                if not lem_tokens:
                    lem_tokens = ["пусто"]
                tokenized_corpus.append(lem_tokens)

                if r["embedding"]:
                    vec = np.frombuffer(r["embedding"], dtype=np.float32)
                    vectors.append(vec)
                else:
                    vectors.append(np.zeros(384, dtype=np.float32))

                self._items.append(
                    {
                        "clause_id": r["clause_id"],
                        "article_id": r["article_id"],
                        "act_id": r["act_id"],
                        "act_name": r["act_name"],
                        "section": r["section"],
                        "chapter": r["chapter"],
                        "article_num": r["article_num"],
                        "article_title": r["article_title"],
                        "clause_num": r["clause_num"],
                        "page_num": r["page_num"],
                        "text": r["text"],
                        "has_deferred_changes": bool(r["has_deferred_changes"]),
                        "deferred_warning": r["deferred_warning"] or "",
                    }
                )

            if tokenized_corpus:
                self._bm25 = BM25Okapi(tokenized_corpus)
                self._embeddings = np.vstack(vectors).astype(np.float32)
            else:
                self._bm25 = None
                self._embeddings = None

            self._loaded = True
            return len(self._items)

    def ensure_ready(self) -> None:
        if not self._loaded:
            self.index_missing_clauses()
            self.reload_index()

    def search(self, query: str, top_k: int = 9) -> List[dict]:
        """Гибридный поиск: возвращает top_k (по умолчанию 9, в диапазоне 8-10) наиболее релевантных норм."""
        self.ensure_ready()
        with self._lock:
            if not self._items or self._bm25 is None or self._embeddings is None:
                return []

            n = len(self._items)
            q_lemmas = lemmatize_text(query)

            # 1. BM25 (морфологический поиск по словам)
            if q_lemmas:
                bm25_scores = np.asarray(self._bm25.get_scores(q_lemmas), dtype=np.float32)
            else:
                bm25_scores = np.zeros(n, dtype=np.float32)

            # 2. Семантический поиск по эмбеддингам
            embedder = self._get_embedder()
            q_prefix = "query: " if "e5" in EMBEDDING_MODEL_NAME.lower() else ""
            q_vec = np.asarray(next(embedder.embed([f"{q_prefix}{query[:1200]}"])), dtype=np.float32)
            q_norm = np.linalg.norm(q_vec)
            if q_norm > 0:
                q_vec = q_vec / q_norm
            vec_scores = self._embeddings @ q_vec

            # 3. Reciprocal Rank Fusion (RRF)
            pool_size = min(n, 40)
            bm25_top_idx = np.argsort(-bm25_scores)[:pool_size]
            vec_top_idx = np.argsort(-vec_scores)[:pool_size]

            rrf_k = 60.0
            fused: Dict[int, float] = {}

            for rank, idx in enumerate(bm25_top_idx, start=1):
                if bm25_scores[idx] > 0:
                    fused[int(idx)] = fused.get(int(idx), 0.0) + 0.5 / (rrf_k + rank)

            for rank, idx in enumerate(vec_top_idx, start=1):
                fused[int(idx)] = fused.get(int(idx), 0.0) + 0.5 / (rrf_k + rank)

            # Бонус, если в запросе явно назван номер статьи (например «ст. 53» или «статья 36»)
            explicit_arts = set(EXPLICIT_ART_RE.findall(query))
            if explicit_arts:
                for idx in list(fused.keys()):
                    if self._items[idx]["article_num"] in explicit_arts:
                        fused[idx] += 0.015

            ranked_indices = sorted(fused.keys(), key=lambda i: fused[i], reverse=True)

            results: List[dict] = []
            for idx in ranked_indices[:top_k]:
                item = dict(self._items[idx])
                item["score"] = round(float(fused[idx]), 5)
                item["bm25_score"] = round(float(bm25_scores[idx]), 4)
                item["vec_score"] = round(float(vec_scores[idx]), 4)
                results.append(item)

            return results


search_engine = HybridSearchEngine()
