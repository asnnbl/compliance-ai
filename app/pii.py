from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Tuple


# IBAN РК (KZ + 18 цифр/букв) и 20-значные расчётные счета
IBAN_RE = re.compile(r"\bKZ[0-9A-Z]{18}\b", re.IGNORECASE)
CARD_RE = re.compile(r"\b(?:\d{4}[-\s]?){3}\d{4}\b")
ACCOUNT_CTX_RE = re.compile(
    r"(?i)(?:р/с|расч[её]тн\w*\s+сч[её]т|сч[её]т|ИИК|IBAN)\s*[:№#]?\s*([A-Z0-9]{16,24})"
)

# ИИН РК: 12 цифр (часто после слова ИИН или отдельно)
IIN_CTX_RE = re.compile(r"(?i)(ИИН\s*[:№#]?\s*)(\d{12})\b")
IIN_BARE_RE = re.compile(r"\b(\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{6})\b")

# Email
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

# Телефоны РК / СНГ
PHONE_RE = re.compile(
    r"(?<!\d)(?:\+7|8)[\s\-]?\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}(?!\d)"
)

# ФИО: кириллица + казахские буквы
CAP = r"[А-ЯЁӘҒҚҢӨҰҮҺІ]"
LOW = r"[а-яёәғқңөұүһі]"
WORD_CAP = rf"{CAP}{LOW}{{1,25}}(?:-{CAP}{LOW}{{1,25}})?"

# Полное ФИО с типичным отчеством (-ович/-евич/-овна/-евна/-ич/-ична/-қызы/-ұлы/-кызы/-улы)
FIO_FULL_RE = re.compile(
    rf"\b({WORD_CAP}\s+{WORD_CAP}\s+{CAP}{LOW}{{2,25}}(?:ович|евич|ич|овна|евна|ична|қызы|ұлы|кызы|улы))\b"
)
# Фамилия И.О. или Фамилия И. О.
FIO_INITIALS_AFTER_RE = re.compile(
    rf"\b({WORD_CAP}\s+{CAP}\.\s?{CAP}\.)"
)
# И.О. Фамилия
FIO_INITIALS_BEFORE_RE = re.compile(
    rf"\b({CAP}\.\s?{CAP}\.\s+{WORD_CAP})\b"
)

# Слова-исключения, которые НЕ являются ФИО
NON_PERSON_PHRASES = {
    "республика казахстан",
    "республики казахстан",
    "республике казахстан",
    "трудовой кодекс",
    "трудового кодекса",
    "гражданский кодекс",
    "университет имени",
    "шакарим университет",
    "министерство науки",
    "правительство республики",
    "национальный банк",
    "конституционный суд",
}


@dataclass
class MaskingResult:
    masked_text: str
    counts: Dict[str, int]
    replacements: List[Dict[str, str]]


def _is_non_person(text: str) -> bool:
    low = text.lower().strip()
    return any(p in low for p in NON_PERSON_PHRASES)


def mask_pii(text: str) -> MaskingResult:
    """
    Маскирует персональные данные перед отправкой в ИИ:
    - ИИН -> [ИИН_N]
    - Телефоны -> [ТЕЛЕФОН_N]
    - Email -> [EMAIL_N]
    - Номера счетов / IBAN / карты -> [СЧЕТ_N]
    - ФИО -> [ФИО_N]
    """
    if not text:
        return MaskingResult(masked_text="", counts={}, replacements=[])

    counts: Dict[str, int] = {
        "ИИН": 0,
        "ТЕЛЕФОН": 0,
        "EMAIL": 0,
        "СЧЕТ": 0,
        "ФИО": 0,
    }
    replacements: List[Dict[str, str]] = []
    seen_map: Dict[Tuple[str, str], str] = {}

    def make_placeholder(kind: str, original: str) -> str:
        key = (kind, original)
        if key in seen_map:
            return seen_map[key]
        counts[kind] += 1
        token = f"[{kind}_{counts[kind]}]"
        seen_map[key] = token
        # Для предпросмотра пользователю показываем частично скрытый оригинал (или сам тип)
        preview = original if len(original) <= 4 else f"{original[:2]}***{original[-2:]}"
        replacements.append({"type": kind, "placeholder": token, "preview": preview})
        return token

    result = text

    # 1. Email
    result = EMAIL_RE.sub(lambda m: make_placeholder("EMAIL", m.group(0)), result)

    # 2. IBAN и банковские счета
    result = IBAN_RE.sub(lambda m: make_placeholder("СЧЕТ", m.group(0)), result)

    def _acct_ctx_sub(m: re.Match) -> str:
        full = m.group(0)
        val = m.group(1)
        if val.startswith("["):
            return full
        ph = make_placeholder("СЧЕТ", val)
        return full.replace(val, ph, 1)

    result = ACCOUNT_CTX_RE.sub(_acct_ctx_sub, result)
    result = CARD_RE.sub(lambda m: make_placeholder("СЧЕТ", m.group(0)), result)

    # 3. Телефоны
    result = PHONE_RE.sub(lambda m: make_placeholder("ТЕЛЕФОН", m.group(0)), result)

    # 4. ИИН (сначала с контекстом «ИИН ...», затем 12-значные по формату даты рождения)
    def _iin_ctx_sub(m: re.Match) -> str:
        return f"{m.group(1)}{make_placeholder('ИИН', m.group(2))}"

    result = IIN_CTX_RE.sub(_iin_ctx_sub, result)
    result = IIN_BARE_RE.sub(lambda m: make_placeholder("ИИН", m.group(1)), result)

    # 5. ФИО
    def _fio_sub(m: re.Match) -> str:
        val = m.group(1)
        if _is_non_person(val):
            return m.group(0)
        return make_placeholder("ФИО", val)

    result = FIO_FULL_RE.sub(_fio_sub, result)
    result = FIO_INITIALS_AFTER_RE.sub(_fio_sub, result)
    result = FIO_INITIALS_BEFORE_RE.sub(_fio_sub, result)

    # Убираем нулевые счётчики из итоговой сводки? Оставляем для наглядности, но также можно фильтровать на UI
    return MaskingResult(
        masked_text=result,
        counts=counts,
        replacements=replacements,
    )
