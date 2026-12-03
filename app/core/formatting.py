"""Форматирование значений для документов и текстовых резюме."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def format_money(value: Decimal) -> str:
    """12345.6 → «12 345,60» (неразрывный пробел между разрядами)."""
    formatted = f"{value:,.2f}".replace(",", "\u00a0").replace(".", ",")
    return formatted


CURRENCY_SYMBOLS = {"RUB": "₽", "USD": "$", "EUR": "€", "KZT": "₸", "BYN": "Br"}


def currency_symbol(code: str) -> str:
    return CURRENCY_SYMBOLS.get(code.upper(), code.upper())


def format_date_ru(value: date) -> str:
    return f"{value.day:02d}.{value.month:02d}.{value.year}"


def slugify(text: str, *, fallback: str = "client") -> str:
    """Латиница для имени файла: кириллица транслитерируется, остальное отбрасывается."""
    lowered = text.lower()
    transliterated = "".join(TRANSLIT.get(char, char) for char in lowered)
    cleaned = re.sub(r"[^a-z0-9]+", "-", transliterated).strip("-")
    return cleaned[:40] or fallback
