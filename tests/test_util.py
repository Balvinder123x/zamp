import pytest

from app.pipeline.extract_local import repair_gstin
from app.util import (fmt_inr, make_gstin, normalize_invoice_number, parse_date, parse_money, validate_gstin,
                      words_to_number)


def test_gstin_checksum_accepts_known_valid():
    assert validate_gstin("27AAPFU0939F1ZV")[0]          # publicly documented sample GSTIN
    assert validate_gstin(make_gstin("29", "AAKCS7314M"))[0]


@pytest.mark.parametrize("bad", ["27AAPFU0939F1ZX", "27AAPFU0939F1Z", "99AAPFU0939F1ZV", "27AAPFU0939F1AV", "", None])
def test_gstin_rejects_typos_and_garbage(bad):
    assert not validate_gstin(bad)[0]


def test_gstin_ocr_repair_uses_checksum():
    # OCR read L1Z0 as LIZO: the checksum picks the only valid interpretation
    assert repair_gstin("29BQXPK4417LIZO") == "29BQXPK4417L1Z0"
    assert repair_gstin("29AAKCS7314M1ZQ") == "29AAKCS7314M1ZQ"


@pytest.mark.parametrize("a,b", [("GLF/2026/0457", "GLF-2026-457"), ("inv 00042", "INV-42"), ("TN/26-27/0981", "tn 26 27 981")])
def test_invoice_number_normalisation(a, b):
    assert normalize_invoice_number(a) == normalize_invoice_number(b)


def test_invoice_number_normalisation_keeps_different_numbers_apart():
    assert normalize_invoice_number("GLF/2026/0457") != normalize_invoice_number("GLF/2026/0502")


@pytest.mark.parametrize("raw,val", [("Rs. 1,23,456.78", 123456.78), ("₹ 79,060.00", 79060.0), ("INR 99", 99.0),
                                     ("105,610.00", 105610.0), ("abc", None)])
def test_parse_money(raw, val):
    assert parse_money(raw) == val


@pytest.mark.parametrize("raw,iso", [("25/11/2026", "2026-11-25"), ("03-Nov-2026", "2026-11-03"), ("Nov 26, 2026", "2026-11-26"),
                                     ("21.11.2026", "2026-11-21"), ("28 November 2026", "2026-11-28"), ("24/11/26", "2026-11-24")])
def test_parse_date_day_first(raw, iso):
    assert parse_date(raw) == iso


@pytest.mark.parametrize("words,val", [
    ("Rupees One Lakh Five Thousand Six Hundred Ten Only", 105610),
    ("Rupees One Lakh Five ThoÜsand Six Hundred Ten Only", 105610),      # OCR accent noise
    ("Rupees Seven Lakh Forty Eight Thousand Eight Hundred Twenty Eight Only", 748828),
    ("Rupees Two Crore Three Lakh and Fifty Paise Only", 20300000.5),
])
def test_amount_in_words(words, val):
    assert words_to_number(words) == val


def test_fmt_inr_indian_grouping():
    assert fmt_inr(12345678.5) == "₹1,23,45,678.50"
    assert fmt_inr(999) == "₹999.00"
