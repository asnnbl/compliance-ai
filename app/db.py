import sqlite3
from pathlib import Path
from typing import Optional
from app.config import DATABASE_PATH


def get_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else DATABASE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def init_db(db_path: Optional[Path] = None) -> None:
    conn = get_connection(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS acts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                short_name TEXT NOT NULL,
                doc_type TEXT NOT NULL DEFAULT 'law',
                source_filename TEXT NOT NULL UNIQUE,
                total_pages INTEGER NOT NULL DEFAULT 0,
                articles_count INTEGER NOT NULL DEFAULT 0,
                clauses_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS articles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                act_id INTEGER NOT NULL REFERENCES acts(id) ON DELETE CASCADE,
                section TEXT NOT NULL DEFAULT '',
                chapter TEXT NOT NULL DEFAULT '',
                article_num TEXT NOT NULL,
                article_title TEXT NOT NULL DEFAULT '',
                full_text TEXT NOT NULL DEFAULT '',
                notes_history TEXT NOT NULL DEFAULT '',
                has_deferred_changes INTEGER NOT NULL DEFAULT 0,
                deferred_warning TEXT NOT NULL DEFAULT '',
                is_excluded INTEGER NOT NULL DEFAULT 0,
                page_start INTEGER NOT NULL DEFAULT 1,
                page_end INTEGER NOT NULL DEFAULT 1,
                UNIQUE(act_id, article_num)
            );

            CREATE TABLE IF NOT EXISTS clauses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                article_id INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
                act_id INTEGER NOT NULL REFERENCES acts(id) ON DELETE CASCADE,
                clause_num TEXT NOT NULL DEFAULT '',
                text TEXT NOT NULL,
                page_num INTEGER NOT NULL DEFAULT 1,
                lemmas TEXT NOT NULL DEFAULT '',
                embedding BLOB
            );

            CREATE INDEX IF NOT EXISTS idx_articles_act_num
                ON articles(act_id, article_num);
            CREATE INDEX IF NOT EXISTS idx_clauses_article
                ON clauses(article_id);
            CREATE INDEX IF NOT EXISTS idx_clauses_act
                ON clauses(act_id);

            CREATE TABLE IF NOT EXISTS checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                doc_names_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                progress INTEGER NOT NULL DEFAULT 0,
                progress_message TEXT NOT NULL DEFAULT '',
                masked_preview_json TEXT NOT NULL DEFAULT '[]',
                pii_stats_json TEXT NOT NULL DEFAULT '{}',
                summary_json TEXT NOT NULL DEFAULT '{}',
                error_message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                completed_at TEXT
            );

            CREATE TABLE IF NOT EXISTS findings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                check_id INTEGER NOT NULL REFERENCES checks(id) ON DELETE CASCADE,
                finding_type TEXT NOT NULL DEFAULT 'law_violation',
                doc_name TEXT NOT NULL DEFAULT '',
                doc_clause TEXT NOT NULL DEFAULT '',
                doc_excerpt TEXT NOT NULL DEFAULT '',
                act_id INTEGER REFERENCES acts(id) ON DELETE SET NULL,
                act_name TEXT NOT NULL DEFAULT '',
                article_num TEXT NOT NULL DEFAULT '',
                article_id INTEGER REFERENCES articles(id) ON DELETE SET NULL,
                clause_ref TEXT NOT NULL DEFAULT '',
                quote TEXT NOT NULL DEFAULT '',
                quote_verified INTEGER NOT NULL DEFAULT 0,
                verification_note TEXT NOT NULL DEFAULT '',
                risk_level TEXT NOT NULL DEFAULT 'средний',
                explanation TEXT NOT NULL DEFAULT '',
                suggested_revision TEXT NOT NULL DEFAULT '',
                deferred_warning TEXT NOT NULL DEFAULT '',
                decision TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_findings_check
                ON findings(check_id);
            """
        )
        conn.commit()
    finally:
        conn.close()
