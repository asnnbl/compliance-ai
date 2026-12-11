import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.search import search_engine

TEST_QUERIES = [
    ("Оплачиваемый ежегодный отпуск педагога вуза 28 календарных дней", "53"),
    ("Испытательный срок для преподавателя устанавливается на 6 месяцев", "36"),
    ("Нормальная продолжительность рабочего времени 45 часов в неделю", "68"),
    ("За опоздание на работу налагается штраф 10000 тенге и выговор одновременно", "64"),
    ("Дистанционное обучение по педагогическим и медицинским специальностям в обычное время", "37-2"),
    ("Срок обучения в магистратуре по научно-педагогическому направлению 1 год", "36"),
    ("Заработная плата выплачивается 20 числа следующего месяца", "113"),
]


def main() -> None:
    t0 = time.time()
    print("Индексация пунктов (морфология + эмбеддинги)...")
    updated = search_engine.index_missing_clauses()
    total = search_engine.reload_index()
    print(f"Готово за {time.time() - t0:.1f}с. Новых проиндексировано: {updated}, всего в индексе: {total}.")

    print("\nПроверка качества гибридного поиска (top-9 на запрос):")
    hits = 0
    for query, expected_art in TEST_QUERIES:
        res = search_engine.search(query, top_k=9)
        found_arts = [f"{r['act_name'][:12]} ст.{r['article_num']}" for r in res]
        is_hit = any(r["article_num"] == expected_art for r in res)
        if is_hit:
            hits += 1
        status = "OK" if is_hit else "MISS"
        print(f"  [{status}] (ожид. ст.{expected_art}) «{query[:65]}»")
        print(f"       Топ-5: {found_arts[:5]}")
    print(f"\nИтого попаданий в топ-9: {hits}/{len(TEST_QUERIES)}")


if __name__ == "__main__":
    main()
