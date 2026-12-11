import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.pii import mask_pii
from app.verifier import verify_quote_against_db


def main() -> None:
    # 1. Тест маскирования ПДн (вымышленные данные)
    sample = (
        "Работник Иванов Иван Иванович (ИИН 900101300123), тел. +7 (701) 555-12-34, "
        "email: ivanov.test@example.kz, счёт KZ123456789012345678, и Смирнова А.Б. "
        "работают в Республике Казахстан."
    )
    res = mask_pii(sample)
    print("Маскированный текст:", res.masked_text)
    print("Счётчики ПДн:", res.counts)
    assert "900101300123" not in res.masked_text
    assert "555-12-34" not in res.masked_text
    assert "ivanov.test@example.kz" not in res.masked_text
    assert "KZ123456789012345678" not in res.masked_text
    assert "Иванов Иван Иванович" not in res.masked_text
    assert "Смирнова А.Б." not in res.masked_text
    assert "Республике Казахстан" in res.masked_text
    print("[OK] Маскирование ПДн работает корректно!")

    # 2. Тест программной верификации цитат
    v_ok = verify_quote_against_db(
        "Трудовой кодекс Республики Казахстан",
        "68",
        "Нормальная продолжительность рабочего времени не должна превышать 40 часов в неделю.",
    )
    assert v_ok.verified is True, f"Ожидалось verified=True, получено {v_ok}"
    print("[OK] Реальная цитата подтверждена:", v_ok.verification_note, "article_id=", v_ok.article_id)

    v_fake = verify_quote_against_db(
        "Трудовой кодекс Республики Казахстан",
        "68",
        "Нормальная продолжительность рабочего времени составляет 50 часов в неделю.",
    )
    assert v_fake.verified is False
    assert "не подтверждено" in v_fake.verification_note
    print("[OK] Выдуманная цитата отклонена:", v_fake.verification_note)

    # 3. Тест подтягивания предупреждения об отложенных изменениях (ст. 43-1 Об образовании)
    v_def = verify_quote_against_db(
        "Об образовании",
        "43-1",
        "разработка и утверждение правил приема в организацию высшего и (или) послевузовского образования",
    )
    assert v_def.verified is True
    assert "01.01.2027" in v_def.deferred_warning
    print("[OK] Предупреждение об отложенных правках подтянуто:", v_def.deferred_warning[:90])


if __name__ == "__main__":
    main()
