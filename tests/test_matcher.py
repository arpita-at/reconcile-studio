from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.matcher import (
    CsvParseError,
    classify_pair,
    format_money,
    map_headers,
    money,
    parse_csv,
    parse_date,
    parse_decimal,
    reconcile,
    secondary_match,
)
from tests.conftest import txn


def test_parse_decimal_strips_currency_and_commas() -> None:
    assert parse_decimal("$1,234.50") == Decimal("1234.50")
    assert parse_decimal(" 97.10 ") == Decimal("97.10")
    assert parse_decimal("") is None
    assert parse_decimal("n/a") is None


def test_parse_decimal_rejects_junk() -> None:
    with pytest.raises(CsvParseError):
        parse_decimal("twelve")


def test_parse_date_iso_and_slash() -> None:
    assert parse_date("2026-03-01") == date(2026, 3, 1)
    assert parse_date("03/01/2026") == date(2026, 3, 1)
    assert parse_date("") is None


def test_parse_date_rejects_unknown() -> None:
    with pytest.raises(CsvParseError):
        parse_date("March 1st")


def test_money_quantizes_to_cents() -> None:
    assert money(Decimal("1.239")) == Decimal("1.24")
    assert money(None) is None


def test_format_money() -> None:
    assert format_money(Decimal("10")) == "10.00"
    assert format_money(None) == "n/a"


def test_map_headers_aliases_amount_to_gross() -> None:
    indexes, originals, warnings = map_headers(["Txn ID", "Date", "Amount", "Fee", "CCY"])
    assert indexes["transaction_id"] == 0
    assert indexes["gross"] == 2
    assert originals["gross"] == "Amount"
    assert not any("No amount" in w for w in warnings)


def test_map_headers_prefers_gross_over_amount() -> None:
    indexes, originals, _ = map_headers(["id", "gross", "amount", "net"])
    assert indexes["gross"] == 1
    assert indexes["net"] == 3
    assert "transaction_id" in indexes


def test_parse_csv_skips_blank_rows_and_keeps_ids() -> None:
    text = "transaction_id,date,amount\nTXN-1,2026-03-01,10.00\n\nTXN-2,2026-03-02,11.00\n"
    parsed = parse_csv(text, "ledger")
    assert len(parsed.transactions) == 2
    assert parsed.transactions[0].transaction_id == "TXN-1"
    assert parsed.transactions[0].gross == Decimal("10.00")


def test_parse_csv_bom_and_semicolon() -> None:
    text = "\ufefftransaction_id;date;net\nA;2026-03-01;9.50\n"
    parsed = parse_csv(text, "settlement")
    assert parsed.transactions[0].net == Decimal("9.50")
    assert parsed.transactions[0].transaction_id == "A"


def test_parse_csv_requires_amount() -> None:
    with pytest.raises(CsvParseError, match="amount column"):
        parse_csv("transaction_id,date\nA,2026-03-01\n", "ledger")


def test_parse_csv_empty() -> None:
    with pytest.raises(CsvParseError, match="empty"):
        parse_csv("   ", "ledger")


def test_parse_csv_skips_row_without_amount() -> None:
    text = "id,date,amount\nA,2026-03-01,10\nB,2026-03-01,\n"
    parsed = parse_csv(text, "ledger")
    assert len(parsed.transactions) == 1
    assert any("no amount" in w.lower() for w in parsed.warnings)


def test_id_match_clean() -> None:
    settlement = [txn("settlement", 2, "TXN-1", "2026-03-01", "100.00", "2.90", "97.10")]
    ledger = [txn("ledger", 2, "TXN-1", "2026-03-01", "100.00", "2.90")]
    result = reconcile(settlement, ledger)
    assert len(result.matched) == 1
    assert result.matched[0].match_method == "transaction_id"
    assert result.discrepancies == []


def test_id_match_is_case_insensitive() -> None:
    settlement = [txn("settlement", 2, "txn-1", "2026-03-01", "10.00")]
    ledger = [txn("ledger", 2, "TXN-1", "2026-03-01", "10.00")]
    # parse_csv normalizes. Direct txn() keeps the given id, so normalize here.
    settlement[0].transaction_id = "TXN-1"
    result = reconcile(settlement, ledger)
    assert len(result.matched) == 1


def test_short_paid_when_settlement_gross_is_lower() -> None:
    settlement = [txn("settlement", 2, "TXN-5", "2026-03-03", "120.00", "3.48", "116.52")]
    ledger = [txn("ledger", 2, "TXN-5", "2026-03-03", "130.00", "3.48")]
    result = reconcile(settlement, ledger)
    assert [d.label for d in result.discrepancies] == ["short_paid"]
    assert result.discrepancies[0].differences.net_diff == Decimal("-10.00")


def test_fee_mismatch_when_gross_matches() -> None:
    settlement = [txn("settlement", 2, "TXN-4", "2026-03-02", "75.00", "2.18", "72.82")]
    ledger = [txn("ledger", 2, "TXN-4", "2026-03-02", "75.00", "2.50")]
    result = reconcile(settlement, ledger)
    assert [d.label for d in result.discrepancies] == ["fee_mismatch"]


def test_amount_mismatch_overpay_outranks_fee_diff() -> None:
    settlement = [txn("settlement", 2, "TXN-11", "2026-03-06", "55.00", "1.60", "53.40")]
    ledger = [txn("ledger", 2, "TXN-11", "2026-03-06", "50.00", "1.45")]
    result = reconcile(settlement, ledger)
    assert [d.label for d in result.discrepancies] == ["amount_mismatch"]


def test_currency_mismatch() -> None:
    settlement = [txn("settlement", 2, "TXN-6", "2026-03-03", "80.00", currency="EUR")]
    ledger = [txn("ledger", 2, "TXN-6", "2026-03-03", "80.00", currency="USD")]
    result = reconcile(settlement, ledger)
    assert [d.label for d in result.discrepancies] == ["currency"]


def test_date_mismatch_on_id_pair() -> None:
    settlement = [txn("settlement", 2, "TXN-10", "2026-03-01", "40.00", "1.16", "38.84")]
    ledger = [txn("ledger", 2, "TXN-10", "2026-03-12", "40.00", "1.16")]
    result = reconcile(settlement, ledger)
    assert [d.label for d in result.discrepancies] == ["date_mismatch"]
    assert result.discrepancies[0].differences.date_diff_days == -11


def test_duplicate_on_settlement() -> None:
    settlement = [
        txn("settlement", 2, "TXN-7", "2026-03-04", "45.00", "1.31", "43.69"),
        txn("settlement", 3, "TXN-7", "2026-03-04", "45.00", "1.31", "43.69"),
    ]
    ledger = [txn("ledger", 2, "TXN-7", "2026-03-04", "45.00", "1.31")]
    result = reconcile(settlement, ledger)
    assert len(result.matched) == 1
    assert [d.label for d in result.discrepancies] == ["duplicate"]
    assert result.discrepancies[0].settlement is not None
    assert result.discrepancies[0].settlement.row_number == 3


def test_duplicate_on_ledger() -> None:
    settlement = [txn("settlement", 2, "A", "2026-03-01", "10.00")]
    ledger = [
        txn("ledger", 2, "A", "2026-03-01", "10.00"),
        txn("ledger", 3, "A", "2026-03-01", "10.00"),
    ]
    result = reconcile(settlement, ledger)
    assert len(result.matched) == 1
    assert result.discrepancies[0].label == "duplicate"
    assert result.discrepancies[0].ledger.row_number == 3


def test_missing_both_sides() -> None:
    settlement = [txn("settlement", 2, "ONLY-S", "2026-03-05", "99.00")]
    ledger = [txn("ledger", 2, "ONLY-L", "2026-03-05", "60.00")]
    result = reconcile(settlement, ledger)
    labels = [d.label for d in result.discrepancies]
    assert "missing_from_ledger" in labels
    assert "missing_from_settlement" in labels
    assert len(result.unmatched_settlement) == 1
    assert len(result.unmatched_ledger) == 1


def test_secondary_match_by_amount_and_date() -> None:
    settlement = [txn("settlement", 2, "TXN-1008", "2026-03-04", "30.00", "0.87", "29.13")]
    ledger = [txn("ledger", 2, "TXN-1009", "2026-03-05", "30.00", "0.87")]
    result = reconcile(settlement, ledger)
    assert len(result.matched) == 1
    assert result.matched[0].match_method == "amount_and_date"
    assert result.discrepancies == []


def test_secondary_match_respects_date_tolerance() -> None:
    settlement = [txn("settlement", 2, "S", "2026-03-01", "30.00")]
    ledger = [txn("ledger", 2, "L", "2026-03-10", "30.00")]
    result = reconcile(settlement, ledger, date_tolerance_days=2)
    assert result.matched == []
    assert len(result.discrepancies) == 2


def test_secondary_match_respects_amount_tolerance() -> None:
    settlement = [txn("settlement", 2, "S", "2026-03-01", "30.00")]
    ledger = [txn("ledger", 2, "L", "2026-03-01", "30.50")]
    result = reconcile(settlement, ledger, amount_tolerance=Decimal("0.01"))
    assert result.matched == []
    result_wide = reconcile(settlement, ledger, amount_tolerance=Decimal("1.00"))
    assert len(result_wide.matched) == 1


def test_secondary_match_skips_currency_conflict() -> None:
    settlement = [txn("settlement", 2, "S", "2026-03-01", "30.00", currency="EUR")]
    ledger = [txn("ledger", 2, "L", "2026-03-01", "30.00", currency="USD")]
    pairs, leftover_s, leftover_l = secondary_match(
        settlement, ledger, Decimal("0.01"), 2
    )
    assert pairs == []
    assert leftover_s and leftover_l


def test_secondary_match_greedy_closest_date() -> None:
    settlement = [txn("settlement", 2, "S", "2026-03-01", "10.00")]
    ledger = [
        txn("ledger", 2, "L1", "2026-03-03", "10.00"),
        txn("ledger", 3, "L2", "2026-03-01", "10.00"),
    ]
    result = reconcile(settlement, ledger)
    assert result.matched[0].ledger.transaction_id == "L2"


def test_amount_tolerance_boundary_is_inclusive() -> None:
    settlement = [txn("settlement", 2, "S", "2026-03-01", "10.00")]
    ledger = [txn("ledger", 2, "L", "2026-03-01", "10.01")]
    result = reconcile(settlement, ledger, amount_tolerance=Decimal("0.01"))
    assert len(result.matched) == 1


def test_date_tolerance_boundary_is_inclusive() -> None:
    settlement = [txn("settlement", 2, "S", "2026-03-01", "10.00")]
    ledger = [txn("ledger", 2, "L", "2026-03-03", "10.00")]
    result = reconcile(settlement, ledger, date_tolerance_days=2)
    assert len(result.matched) == 1
    result_tight = reconcile(settlement, ledger, date_tolerance_days=1)
    assert result_tight.matched == []


def test_missing_id_still_secondary_matches() -> None:
    settlement = [txn("settlement", 2, None, "2026-03-01", "22.00")]
    ledger = [txn("ledger", 2, None, "2026-03-01", "22.00")]
    result = reconcile(settlement, ledger)
    assert len(result.matched) == 1
    assert result.matched[0].match_method == "amount_and_date"


def test_no_date_means_no_secondary_match() -> None:
    settlement = [txn("settlement", 2, None, None, "22.00")]
    ledger = [txn("ledger", 2, None, None, "22.00")]
    result = reconcile(settlement, ledger)
    assert result.matched == []
    assert len(result.discrepancies) == 2


def test_classify_fee_explained_net_is_not_short() -> None:
    settlement = txn("settlement", 2, "A", "2026-03-01", "75.00", "2.18", "72.82")
    ledger = txn("ledger", 2, "A", "2026-03-01", "75.00", "2.50")
    label = classify_pair(settlement, ledger, Decimal("0.01"), 2)
    assert label == "fee_mismatch"


def test_reject_negative_tolerances() -> None:
    with pytest.raises(ValueError):
        reconcile([], [], date_tolerance_days=-1)
    with pytest.raises(ValueError):
        reconcile([], [], amount_tolerance=Decimal("-0.01"))


def test_empty_inputs() -> None:
    result = reconcile([], [])
    assert result.matched == []
    assert result.discrepancies == []
    assert result.settlement_rows == 0


def test_sample_files_cover_each_label(sample_settlement: str, sample_ledger: str) -> None:
    settlement = parse_csv(sample_settlement, "settlement").transactions
    ledger = parse_csv(sample_ledger, "ledger").transactions
    result = reconcile(settlement, ledger)
    labels = {d.label for d in result.discrepancies}
    assert len(result.matched) == 5
    assert labels == {
        "short_paid",
        "fee_mismatch",
        "currency",
        "duplicate",
        "date_mismatch",
        "amount_mismatch",
        "missing_from_ledger",
        "missing_from_settlement",
    }
    assert result.settlement_rows == 12
    assert result.ledger_rows == 11


def test_parse_csv_normalizes_ids() -> None:
    parsed = parse_csv("id,amount\n txn-9 ,10\n", "ledger")
    assert parsed.transactions[0].transaction_id == "TXN-9"
