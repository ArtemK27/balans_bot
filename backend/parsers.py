"""Exact integer parsers for monetary amounts and family shares (zero floats)."""

from __future__ import annotations

import re

MAX_AMOUNT_KOPECKS = 100_000_000_00  # 100 000 000 RUB
MAX_PERSONS_X100 = 10_000  # 100.00 persons

_CURRENCY_SUFFIX_RE = re.compile(r"(?:руб\.?|р\.?|₽)$", re.IGNORECASE)
_DECIMAL_RE = re.compile(r"^(\d+)(?:[.,](\d{1,2}))?$")


class ParseError(ValueError):
    """Raised when a user-supplied amount or share string is invalid."""


def _parse_single_decimal_x100(token: str, *, allow_currency: bool) -> int:
    cleaned = token.strip()
    if not cleaned:
        raise ParseError("Пустое значение")

    if allow_currency:
        cleaned = _CURRENCY_SUFFIX_RE.sub("", cleaned).strip()

    match = _DECIMAL_RE.match(cleaned)
    if not match:
        raise ParseError(f"Некорректное число: {token!r}")

    whole_str, frac_str = match.group(1), match.group(2)
    whole = int(whole_str)
    if frac_str is None:
        frac = 0
    elif len(frac_str) == 1:
        frac = int(frac_str) * 10
    else:
        frac = int(frac_str)

    return whole * 100 + frac


def parse_amount_kopecks(raw: str) -> int:
    """Parse an amount, refund (leading '-'), or simple addition expression into integer kopecks (!= 0).

    Supported formats:
      - '5664', '5664,50', '5664.50', '5664,5', '5664р', '5664руб.', '5664₽'
      - '1200+350', '1200+350,50+49.50', '1200+350р'
      - '-2000', '-2000,50', '-2000р', '−1500₽' (refunds)
    """
    text = raw.strip()
    if not text:
        raise ParseError("Сумма не указана")

    negative = False
    if text[0] in ("-", "\u2212"):
        negative = True
        text = text[1:].strip()
        if not text:
            raise ParseError(f"Некорректная сумма: {raw!r}")
        if "+" in text:
            raise ParseError(f"Для возврата укажите одно число без сложения: {raw!r}")

    # Allow currency suffix at the end of the whole expression as well as per term.
    text = _CURRENCY_SUFFIX_RE.sub("", text).strip()
    if not text:
        raise ParseError(f"Некорректная сумма: {raw!r}")

    parts = text.split("+")
    total_kopecks = 0
    for part in parts:
        part_stripped = part.strip()
        if not part_stripped:
            raise ParseError(f"Некорректное выражение суммы: {raw!r}")
        term = _parse_single_decimal_x100(part_stripped, allow_currency=True)
        if term <= 0:
            raise ParseError(f"Слагаемое должно быть больше нуля: {raw!r}")
        total_kopecks += term

    if total_kopecks <= 0:
        raise ParseError("Сумма не может быть равна нулю")
    if total_kopecks > MAX_AMOUNT_KOPECKS:
        raise ParseError("Сумма превышает допустимый предел")

    return -total_kopecks if negative else total_kopecks


def parse_persons_x100(raw: str) -> int:
    """Parse a family size / share count into integer hundredths (> 0).

    Examples: '2' -> 200, '2.5' -> 250, '2,5' -> 250, '0.5' -> 50.
    """
    text = raw.strip()
    if not text:
        raise ParseError("Не указана доля участников")

    value = _parse_single_decimal_x100(text, allow_currency=False)
    if value <= 0:
        raise ParseError("Доля участников должна быть больше нуля")
    if value > MAX_PERSONS_X100:
        raise ParseError("Доля участников превышает допустимый предел")

    return value
