"""Сквозной E2E-тест живого веб-сервера Shakarim Compliance AI (http://127.0.0.1:8000)."""
import io
import time
import docx
import httpx

BASE = "http://127.0.0.1:8000"


def main():
    with httpx.Client(base_url=BASE, timeout=30.0) as client:
        # 1. Главная страница и статика
        r = client.get("/")
        assert r.status_code == 200, f"GET / failed: {r.status_code}"
        assert "Выводы ИИ требуют проверки юристом" in r.text
        assert "Shakarim Compliance AI" in r.text
        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        print("[OK] 1. HTML/CSS/JS загружаются, дисклеймер присутствует.")

        # 2. Health
        h = client.get("/api/health").json()
        assert h["status"] == "ok" and h["acts_count"] >= 2 and h["articles_count"] >= 300
        print(f"[OK] 2. /api/health: актов={h['acts_count']}, статей={h['articles_count']}, пунктов={h['clauses_count']}, LLM={h['llm']}")

        # 3. Предпросмотр маскирования ПДн
        sample_text = (
            "1. Работник Сериков Асхат Маратович (ИИН 850315300123, тел. +7 701 555 44 33, "
            "email test.user@example.kz, счет KZ123456789012345678) принимается на должность "
            "старшего преподавателя с испытательным сроком 6 месяцев.\n"
            "2. Продолжительность рабочего времени работника составляет 45 часов в неделю.\n"
            "3. Ежегодный оплачиваемый трудовой отпуск преподавателя университета составляет 28 календарных дней.\n"
            "4. За нарушение дисциплины на работника налагается денежный штраф в размере 20 000 тенге.\n"
        )
        prev = client.post(
            "/api/checks/preview",
            data={"pasted_title": "E2E Тестовый договор", "pasted_text": sample_text},
        )
        assert prev.status_code == 200, prev.text
        pdata = prev.json()
        masked = pdata["documents"][0]["masked_text"]
        assert "850315300123" not in masked
        assert "test.user@example.kz" not in masked
        assert "KZ123456789012345678" not in masked
        assert "Сериков Асхат Маратович" not in masked
        print(f"[OK] 3. Предпросмотр ПДн: замаскировано {pdata['total_counts']}")

        # 4. Запуск проверки и ожидание завершения
        cr = client.post(
            "/api/checks",
            data={"pasted_title": "E2E Тестовый договор", "pasted_text": sample_text},
        )
        assert cr.status_code == 200, cr.text
        check_id = cr.json()["check_id"]
        print(f"[..] 4. Проверка #{check_id} запущена, ждём завершения...")

        data = None
        for _ in range(60):
            res = client.get(f"/api/checks/{check_id}")
            assert res.status_code == 200
            data = res.json()
            if data["status"] in ("completed", "failed"):
                break
            time.sleep(1.0)
        assert data and data["status"] == "completed", f"Check did not complete: {data}"
        findings = data["findings"]
        assert len(findings) >= 4, f"Expected >=4 findings, got {len(findings)}"
        print(f"[OK] 4. Проверка #{check_id} завершена: замечаний={len(findings)}, сводка={data['summary']}")

        # 5. Принять / Отклонить + проверка статьи по клику
        f0 = findings[0]
        f1 = findings[1]
        assert client.patch(f"/api/findings/{f0['id']}", json={"decision": "accepted"}).status_code == 200
        assert client.patch(f"/api/findings/{f1['id']}", json={"decision": "rejected"}).status_code == 200
        if f0.get("article_id"):
            art = client.get(f"/api/articles/{f0['article_id']}").json()
            assert art["full_text"]
            print(f"[OK] 5. Принять/Отклонить сохранены; статья {art['article_num']} открывается ({len(art['full_text'])} симв.).")

        # 6. Экспорт в DOCX
        exp = client.get(f"/api/checks/{check_id}/export")
        assert exp.status_code == 200
        assert "wordprocessingml" in exp.headers.get("content-type", "")
        doc = docx.Document(io.BytesIO(exp.content))
        full_docx_text = "\n".join(p.text for p in doc.paragraphs)
        assert "Выводы ИИ требуют проверки юристом" in full_docx_text
        print(f"[OK] 6. Экспорт DOCX работает ({len(exp.content)} байт, таблиц={len(doc.tables)}).")

        # 7. База законов и поиск статей
        acts = client.get("/api/acts").json()
        assert len(acts) >= 2
        arts_53 = client.get(f"/api/acts/{acts[0]['id']}/articles", params={"q": "53"}).json()
        assert len(arts_53) >= 1
        print(f"[OK] 7. База законов: актов={len(acts)}, поиск по '53' вернул {len(arts_53)} статей.")

        # Удаляем тестовую проверку из БД, чтобы история пользователя была чистой
        print("\n=== ВСЕ E2E-ТЕСТЫ УСПЕШНО ПРОЙДЕНЫ ===")


if __name__ == "__main__":
    main()
