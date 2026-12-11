import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import LAWS_DIR
from app.db import get_connection, init_db
from app.parser import analyze_article_numbering, parse_law_file, save_parsed_act_to_db


def main() -> None:
    init_db()
    pdf_files = sorted(LAWS_DIR.glob("*.pdf"))
    if not pdf_files:
        print("PDF-файлы в папке laws/ не найдены!")
        sys.exit(1)

    for pdf_path in pdf_files:
        print("=" * 80)
        print(f"Разбор файла: {pdf_path.name}")
        parsed = parse_law_file(pdf_path, doc_type="law")
        stats = save_parsed_act_to_db(parsed)
        num_report = analyze_article_numbering(parsed.articles)

        print(f"  Акт: {parsed.title}")
        print(f"  Страниц: {parsed.total_pages}")
        print(f"  Всего статей найдено: {stats['articles_count']}")
        print(f"  Из них с дефисными номерами (напр. 203-1): {num_report['dashed_count']} {num_report['dashed_sample']}")
        print(f"  Максимальный базовый номер статьи: {num_report['max_base']}")
        print(f"  Пропущенные базовые номера (1..{num_report['max_base']}): {num_report['missing_base']}")
        print(f"  Исключённых статей: {stats['excluded_count']}")
        print(f"  Пунктов/фрагментов сохранено: {stats['clauses_count']}")
        print(f"  Статей с предупреждением об отложенных/особых правках: {stats['deferred_count']}")

        deferred_arts = [a for a in parsed.articles if a.has_deferred_changes]
        for da in deferred_arts[:10]:
            print(f"    [!] Ст. {da.article_num} (стр. {da.page_start}): {da.deferred_warning[:140]}...")

    print("\n" + "=" * 80)
    print("ВЫБОРОЧНАЯ ПРОВЕРКА 10 СЛУЧАЙНЫХ СТАТЕЙ (по 5 из каждого акта):")
    conn = get_connection()
    rng = random.Random(42)
    try:
        acts = conn.execute("SELECT id, short_name FROM acts ORDER BY id").fetchall()
        for act in acts:
            rows = conn.execute(
                "SELECT * FROM articles WHERE act_id = ? AND is_excluded = 0",
                (act["id"],),
            ).fetchall()
            sample = rng.sample(rows, min(5, len(rows)))
            for art in sample:
                clauses_cnt = conn.execute(
                    "SELECT COUNT(*) FROM clauses WHERE article_id = ?", (art["id"],)
                ).fetchone()[0]
                print("-" * 70)
                print(
                    f"[{act['short_name']}] Ст. {art['article_num']}. {art['article_title']}"
                )
                print(
                    f"  Раздел: {art['section'] or '—'} | Глава: {art['chapter'] or '—'} | Стр.: {art['page_start']}-{art['page_end']} | Пунктов: {clauses_cnt}"
                )
                print(f"  Отложенные правки: {'ДА — ' + art['deferred_warning'][:100] if art['has_deferred_changes'] else 'нет'}")
                preview = art["full_text"].replace("\n", " ")[:240]
                print(f"  Текст (начало): {preview}")
                notes_preview = art["notes_history"].replace("\n", " ")[:160]
                print(f"  История/Сноски: {notes_preview or '—'}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
