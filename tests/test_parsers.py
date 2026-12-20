"""Tests for exact integer amount and family-share parsers."""

from __future__ import annotations

import pytest

from backend.parsers import ParseError, parse_amount_kopecks, parse_persons_x100


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("5664", 566400),
        ("5664,50", 566450),
        ("5664.50", 566450),
        ("5664,5", 566450),
        ("5664.05", 566405),
        ("5664р", 566400),
        ("5664Р.", 566400),
        ("5664руб", 566400),
        ("5664руб.", 566400),
        ("5664₽", 566400),
        ("1200+350", 155000),
        ("1200+350,50+49.50", 160000),
        ("1200р+350р", 155000),
        ("1200+350₽", 155000),
        ("0.01", 1),
        ("-100", -10000),
        ("-2000", -200000),
        ("-2000,50", -200050),
        ("-2000р", -200000),
        ("\u22121500₽", -150000),
    ],
)
def test_parse_amount_kopecks_valid(raw: str, expected: int) -> None:
    assert parse_amount_kopecks(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "0",
        "0.00",
        "-0",
        "-0.00",
        "--100",
        "-100+50",
        "100-50",
        "100+0",
        "1200+",
        "+1200",
        "10.123",
        "abc",
        "р",
        "100*2",
        "999999999999",
    ],
)
def test_parse_amount_kopecks_invalid(raw: str) -> None:
    with pytest.raises(ParseError):
        parse_amount_kopecks(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1", 100),
        ("2", 200),
        ("2.5", 250),
        ("2,5", 250),
        ("0.5", 50),
        ("0,5", 50),
        ("1.25", 125),
    ],
)
def test_parse_persons_x100_valid(raw: str, expected: int) -> None:
    assert parse_persons_x100(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "0", "0.0", "-2", "2.555", "2р", "abc", "101"],
)
def test_parse_persons_x100_invalid(raw: str) -> None:
    with pytest.raises(ParseError):
        parse_persons_x100(raw)
