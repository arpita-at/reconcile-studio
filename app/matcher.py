"""Deterministic settlement-to-ledger matching.

Pure functions. No I/O, no network, no LLM. Money uses Decimal.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from typing import Iterable, Optional

CENTS = Decimal("0.01")
DEFAULT_AMOUNT_TOLERANCE = Decimal("0.01")
DEFAULT_DATE_TOLERANCE_DAYS = 2

CANONICAL_FIELDS = (
    "transaction_id",
    "date",
    "gross",
    "fee",
    "net",
    "currency",
    "description",
)

# First match wins per field. More specific names are listed first.
HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "transaction_id": (
        "transaction_id",
        "transactionid",
        "txn_id",
        "txnid",
        "tx_id",
        "txid",
        "payout_id",
        "payoutid",
        "payment_id",
        "paymentid",
        "settlement_id",
        "settlementid",
        "external_id",
        "externalid",
        "gateway_id",
        "gatewayid",
        "merchant_reference",
        "merchant_ref",
        "order_id",
        "orderid",
        "reference_id",
        "referenceid",
        "reference",
        "ref",
        "id",
    ),
    "date": (
        "settlement_date",
        "transaction_date",
        "payout_date",
        "payment_date",
        "processed_date",
        "posted_date",
        "value_date",
        "txn_date",
        "created_at",
        "date",
    ),
    "gross": (
        "gross_amount",
        "gross",
        "sale_amount",
        "sales_amount",
        "original_amount",
        "transaction_amount",
        "txn_amount",
        "amount",
        "total",
        "value",
    ),
    "fee": (
        "processing_fee",
        "gateway_fee",
        "service_fee",
        "commission",
        "fees",
        "fee",
        "charges",
        "charge",
    ),
    "net": (
        "net_amount",
        "payout_amount",
        "settled_amount",
        "settlement_amount",
        "paid_amount",
        "payout",
        "deposit",
        "net",
    ),
    "currency": (
        "currency_code",
        "currency",
        "ccy",
        "curr",
    ),
    "description": (
        "description",
        "narrative",
        "details",
        "memo",
        "notes",
        "note",
        "comment",
        "desc",
    ),
}

DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d-%m-%Y",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%m/%d/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M:%S",
)


class CsvParseError(ValueError):
    """The file is not a usable settlement or ledger CSV."""


@dataclass
class Transaction:
    source: str
    row_number: int
    transaction_id: Optional[str]
    date: Optional[date]
    gross: Optional[Decimal]
    fee: Optional[Decimal]
    net: Optional[Decimal]
    currency: Optional[str]
    description: str
    raw: dict[str, str] = field(default_factory=dict)


@dataclass
class Differences:
    gross_diff: Optional[Decimal] = None
    fee_diff: Optional[Decimal] = None
    net_diff: Optional[Decimal] = None
    date_diff_days: Optional[int] = None
    settlement_gross: Optional[Decimal] = None
    ledger_gross: Optional[Decimal] = None
    settlement_fee: Optional[Decimal] = None
    ledger_fee: Optional[Decimal] = None
    settlement_net: Optional[Decimal] = None
    ledger_net: Optional[Decimal] = None


@dataclass
class ParseResult:
    transactions: list[Transaction]
    column_map: dict[str, str]
    warnings: list[str]
    row_count: int


@dataclass
class Discrepancy:
    label: str
    settlement: Optional[Transaction]
    ledger: Optional[Transaction]
    differences: Differences
    match_method: Optional[str] = None
    explanation: str = ""
    explanation_source: str = "rules"


@dataclass
class MatchedPair:
    settlement: Transaction
    ledger: Transaction
    match_method: str
    differences: Differences


@dataclass
class ReconcileResult:
    matched: list[MatchedPair]
    discrepancies: list[Discrepancy]
    unmatched_settlement: list[Transaction]
    unmatched_ledger: list[Transaction]
    settlement_rows: int
    ledger_rows: int
    settings: dict


def money(value: Optional[Decimal]) -> Optional[Decimal]:
    """Quantize to cents with banker's rounding, or return None."""
    if value is None:
        return None
    return value.quantize(CENTS, rounding=ROUND_HALF_EVEN)


def format_money(value: Optional[Decimal]) -> str:
    if value is None:
        return "n/a"
    quantized = money(value)
    assert quantized is not None
    return f"{quantized:.2f}"


def parse_decimal(raw: Optional[str]) -> Optional[Decimal]:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text or text in {".", "-", "+", "na", "n/a", "none", "null"}:
        return None
    text = text.replace(",", "")
    text = text.replace(" ", "")
    text = text.replace("$", "")
    text = text.replace("€", "")
    text = text.replace("£", "")
    if text.endswith("%"):
        return None
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise CsvParseError(f"Could not parse amount '{raw}'.") from exc


def parse_date(raw: Optional[str]) -> Optional[date]:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith("Z") and "T" in text:
        text = text[:-1]
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        pass
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise CsvParseError(f"Could not parse date '{raw}'. Use ISO dates such as 2026-03-01.")


def normalize_header(header: str) -> str:
    text = header.strip().lower().lstrip("\ufeff")
    text = re.sub(r"[\s\-]+", "_", text)
    text = re.sub(r"[^a-z0-9_]", "", text)
    return text


def normalize_id(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    text = str(raw).strip().upper()
    return text or None


def normalize_currency(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    text = str(raw).strip().upper()
    if not text:
        return None
    if len(text) > 8:
        text = text[:8]
    return text


def map_headers(headers: Iterable[str]) -> tuple[dict[str, int], dict[str, str], list[str]]:
    """Map canonical field name -> column index.

    Exact canonical names win over aliases. If both `gross` and `amount`
    exist, `amount` is left unused because `gross` is the better fit.
    """
    normalized: list[tuple[int, str, str]] = []
    for index, original in enumerate(headers):
        normalized.append((index, original, normalize_header(original)))

    used_indexes: set[int] = set()
    field_to_index: dict[str, int] = {}
    field_to_original: dict[str, str] = {}
    warnings: list[str] = []

    by_norm = {norm: (index, original) for index, original, norm in normalized}

    for field_name in CANONICAL_FIELDS:
        if field_name in by_norm:
            index, original = by_norm[field_name]
            if index not in used_indexes:
                field_to_index[field_name] = index
                field_to_original[field_name] = original
                used_indexes.add(index)

    for field_name, aliases in HEADER_ALIASES.items():
        if field_name in field_to_index:
            continue
        for alias in aliases:
            if alias in by_norm:
                index, original = by_norm[alias]
                if index in used_indexes:
                    continue
                field_to_index[field_name] = index
                field_to_original[field_name] = original
                used_indexes.add(index)
                break

    if "gross" not in field_to_index and "net" not in field_to_index:
        warnings.append("No amount column found (looked for amount, gross, net, payout).")
    if "transaction_id" not in field_to_index:
        warnings.append("No transaction id column found. Matching will use amount and date only.")
    if "date" not in field_to_index:
        warnings.append("No date column found. Amount-and-date matching will not run.")

    return field_to_index, field_to_original, warnings


def _cell(row: list[str], index: Optional[int]) -> Optional[str]:
    if index is None:
        return None
    if index >= len(row):
        return None
    return row[index]


def parse_csv(text: str, source: str) -> ParseResult:
    """Parse a settlement or ledger CSV into transactions."""
    if text is None:
        raise CsvParseError("File is empty.")
    raw = text.lstrip("\ufeff")
    if not raw.strip():
        raise CsvParseError("File is empty.")

    sample = raw[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel

    reader = csv.reader(io.StringIO(raw), dialect)
    try:
        headers = next(reader)
    except StopIteration as exc:
        raise CsvParseError("File has no header row.") from exc

    if not any(h.strip() for h in headers):
        raise CsvParseError("File has no header row.")

    field_to_index, field_to_original, warnings = map_headers(headers)
    if "gross" not in field_to_index and "net" not in field_to_index:
        raise CsvParseError(
            "Could not find an amount column. Expected one of: amount, gross, net, payout."
        )

    transactions: list[Transaction] = []
    data_rows = 0
    for row in reader:
        if not row or not any(cell.strip() for cell in row):
            continue
        data_rows += 1
        original_headers = [h.strip() for h in headers]
        raw_map = {}
        for i, header in enumerate(original_headers):
            if i < len(row):
                raw_map[header] = row[i]

        gross = parse_decimal(_cell(row, field_to_index.get("gross")))
        fee = parse_decimal(_cell(row, field_to_index.get("fee")))
        net = parse_decimal(_cell(row, field_to_index.get("net")))
        txn_date = parse_date(_cell(row, field_to_index.get("date")))
        description = (_cell(row, field_to_index.get("description")) or "").strip()

        if gross is None and net is None:
            warnings.append(f"Row {data_rows + 1} has no amount and was skipped.")
            continue

        transactions.append(
            Transaction(
                source=source,
                row_number=data_rows + 1,
                transaction_id=normalize_id(_cell(row, field_to_index.get("transaction_id"))),
                date=txn_date,
                gross=money(gross),
                fee=money(fee),
                net=money(net),
                currency=normalize_currency(_cell(row, field_to_index.get("currency"))),
                description=description,
                raw=raw_map,
            )
        )

    return ParseResult(
        transactions=transactions,
        column_map=field_to_original,
        warnings=warnings,
        row_count=data_rows,
    )


def implied_net(txn: Transaction) -> Optional[Decimal]:
    if txn.net is not None:
        return txn.net
    if txn.gross is not None and txn.fee is not None:
        return money(txn.gross - txn.fee)
    return None


def comparable_amount(txn: Transaction) -> Optional[Decimal]:
    if txn.gross is not None:
        return txn.gross
    if txn.net is not None:
        return txn.net
    return None


def build_differences(settlement: Transaction, ledger: Transaction) -> Differences:
    s_net = implied_net(settlement)
    l_net = implied_net(ledger)
    gross_diff = None
    fee_diff = None
    net_diff = None
    date_diff = None
    if settlement.gross is not None and ledger.gross is not None:
        gross_diff = money(settlement.gross - ledger.gross)
    if settlement.fee is not None and ledger.fee is not None:
        fee_diff = money(settlement.fee - ledger.fee)
    if s_net is not None and l_net is not None:
        net_diff = money(s_net - l_net)
    if settlement.date is not None and ledger.date is not None:
        date_diff = (settlement.date - ledger.date).days
    return Differences(
        gross_diff=gross_diff,
        fee_diff=fee_diff,
        net_diff=net_diff,
        date_diff_days=date_diff,
        settlement_gross=settlement.gross,
        ledger_gross=ledger.gross,
        settlement_fee=settlement.fee,
        ledger_fee=ledger.fee,
        settlement_net=s_net,
        ledger_net=l_net,
    )


def _exceeds(value: Optional[Decimal], tolerance: Decimal) -> bool:
    return value is not None and abs(value) > tolerance


def classify_pair(
    settlement: Transaction,
    ledger: Transaction,
    amount_tolerance: Decimal,
    date_tolerance_days: int,
) -> str:
    """Return a discrepancy label, or 'matched' if the pair is clean."""
    diffs = build_differences(settlement, ledger)

    if (
        settlement.currency
        and ledger.currency
        and settlement.currency != ledger.currency
    ):
        return "currency"

    gross_mismatch = _exceeds(diffs.gross_diff, amount_tolerance)
    fee_mismatch = _exceeds(diffs.fee_diff, amount_tolerance)
    net_mismatch = _exceeds(diffs.net_diff, amount_tolerance)

    settlement_short = False
    if diffs.net_diff is not None and diffs.net_diff < -amount_tolerance:
        fee_explains_net = (
            diffs.fee_diff is not None
            and abs(diffs.net_diff + diffs.fee_diff) <= amount_tolerance
            and not gross_mismatch
        )
        if not fee_explains_net:
            settlement_short = True
    elif diffs.gross_diff is not None and diffs.gross_diff < -amount_tolerance:
        settlement_short = True

    if settlement_short:
        return "short_paid"
    if gross_mismatch or (net_mismatch and not fee_mismatch):
        return "amount_mismatch"
    if fee_mismatch:
        return "fee_mismatch"
    if (
        diffs.date_diff_days is not None
        and abs(diffs.date_diff_days) > date_tolerance_days
    ):
        return "date_mismatch"
    return "matched"


def _pair_discrepancy(
    label: str,
    settlement: Transaction,
    ledger: Transaction,
    match_method: str,
) -> Discrepancy:
    return Discrepancy(
        label=label,
        settlement=settlement,
        ledger=ledger,
        differences=build_differences(settlement, ledger),
        match_method=match_method,
    )


def _group_by_id(txns: list[Transaction]) -> tuple[dict[str, list[Transaction]], list[Transaction]]:
    grouped: dict[str, list[Transaction]] = {}
    no_id: list[Transaction] = []
    for txn in txns:
        if txn.transaction_id:
            grouped.setdefault(txn.transaction_id, []).append(txn)
        else:
            no_id.append(txn)
    return grouped, no_id


def _currencies_compatible(left: Transaction, right: Transaction) -> bool:
    if not left.currency or not right.currency:
        return True
    return left.currency == right.currency


def _within_amount(left: Transaction, right: Transaction, tolerance: Decimal) -> bool:
    left_amount = comparable_amount(left)
    right_amount = comparable_amount(right)
    if left_amount is None or right_amount is None:
        return False
    return abs(left_amount - right_amount) <= tolerance


def secondary_match(
    settlement: list[Transaction],
    ledger: list[Transaction],
    amount_tolerance: Decimal,
    date_tolerance_days: int,
) -> tuple[list[tuple[Transaction, Transaction]], list[Transaction], list[Transaction]]:
    """Greedy 1:1 match on amount and date. Closest date wins, then closest amount."""
    candidates: list[tuple[int, Decimal, int, int]] = []
    for i, s_txn in enumerate(settlement):
        if s_txn.date is None:
            continue
        for j, l_txn in enumerate(ledger):
            if l_txn.date is None:
                continue
            if not _currencies_compatible(s_txn, l_txn):
                continue
            if not _within_amount(s_txn, l_txn, amount_tolerance):
                continue
            date_gap = abs((s_txn.date - l_txn.date).days)
            if date_gap > date_tolerance_days:
                continue
            amount_gap = abs(
                (comparable_amount(s_txn) or Decimal("0"))
                - (comparable_amount(l_txn) or Decimal("0"))
            )
            candidates.append((date_gap, amount_gap, i, j))

    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    used_s: set[int] = set()
    used_l: set[int] = set()
    pairs: list[tuple[Transaction, Transaction]] = []
    for _date_gap, _amount_gap, i, j in candidates:
        if i in used_s or j in used_l:
            continue
        used_s.add(i)
        used_l.add(j)
        pairs.append((settlement[i], ledger[j]))

    leftover_s = [txn for i, txn in enumerate(settlement) if i not in used_s]
    leftover_l = [txn for j, txn in enumerate(ledger) if j not in used_l]
    return pairs, leftover_s, leftover_l


def reconcile(
    settlement: list[Transaction],
    ledger: list[Transaction],
    *,
    amount_tolerance: Decimal = DEFAULT_AMOUNT_TOLERANCE,
    date_tolerance_days: int = DEFAULT_DATE_TOLERANCE_DAYS,
) -> ReconcileResult:
    """Match settlement rows to ledger rows and categorize leftovers.

    1. Pair by normalized transaction id (first with first, extras are duplicates).
    2. Pair remaining rows by amount and date within tolerance.
    3. Label leftover rows as missing on the other side.
    """
    if date_tolerance_days < 0:
        raise ValueError("date_tolerance_days must be >= 0.")
    if amount_tolerance < 0:
        raise ValueError("amount_tolerance must be >= 0.")

    matched: list[MatchedPair] = []
    discrepancies: list[Discrepancy] = []
    leftover_s: list[Transaction] = []
    leftover_l: list[Transaction] = []

    s_by_id, s_no_id = _group_by_id(settlement)
    l_by_id, l_no_id = _group_by_id(ledger)
    leftover_s.extend(s_no_id)
    leftover_l.extend(l_no_id)

    for txn_id in sorted(set(s_by_id) | set(l_by_id)):
        s_list = s_by_id.get(txn_id, [])
        l_list = l_by_id.get(txn_id, [])
        paired = min(len(s_list), len(l_list))
        for i in range(paired):
            s_txn = s_list[i]
            l_txn = l_list[i]
            label = classify_pair(
                s_txn, l_txn, amount_tolerance, date_tolerance_days
            )
            diffs = build_differences(s_txn, l_txn)
            if label == "matched":
                matched.append(
                    MatchedPair(
                        settlement=s_txn,
                        ledger=l_txn,
                        match_method="transaction_id",
                        differences=diffs,
                    )
                )
            else:
                discrepancies.append(
                    _pair_discrepancy(label, s_txn, l_txn, "transaction_id")
                )
        if paired > 0:
            for extra in s_list[paired:]:
                discrepancies.append(
                    Discrepancy(
                        label="duplicate",
                        settlement=extra,
                        ledger=None,
                        differences=Differences(
                            settlement_gross=extra.gross,
                            settlement_fee=extra.fee,
                            settlement_net=implied_net(extra),
                        ),
                        match_method="transaction_id",
                    )
                )
            for extra in l_list[paired:]:
                discrepancies.append(
                    Discrepancy(
                        label="duplicate",
                        settlement=None,
                        ledger=extra,
                        differences=Differences(
                            ledger_gross=extra.gross,
                            ledger_fee=extra.fee,
                            ledger_net=implied_net(extra),
                        ),
                        match_method="transaction_id",
                    )
                )
        else:
            leftover_s.extend(s_list)
            leftover_l.extend(l_list)

    secondary_pairs, leftover_s, leftover_l = secondary_match(
        leftover_s, leftover_l, amount_tolerance, date_tolerance_days
    )
    for s_txn, l_txn in secondary_pairs:
        label = classify_pair(s_txn, l_txn, amount_tolerance, date_tolerance_days)
        diffs = build_differences(s_txn, l_txn)
        if label == "matched":
            matched.append(
                MatchedPair(
                    settlement=s_txn,
                    ledger=l_txn,
                    match_method="amount_and_date",
                    differences=diffs,
                )
            )
        else:
            discrepancies.append(
                _pair_discrepancy(label, s_txn, l_txn, "amount_and_date")
            )

    for txn in leftover_s:
        discrepancies.append(
            Discrepancy(
                label="missing_from_ledger",
                settlement=txn,
                ledger=None,
                differences=Differences(
                    settlement_gross=txn.gross,
                    settlement_fee=txn.fee,
                    settlement_net=implied_net(txn),
                ),
            )
        )
    for txn in leftover_l:
        discrepancies.append(
            Discrepancy(
                label="missing_from_settlement",
                settlement=None,
                ledger=txn,
                differences=Differences(
                    ledger_gross=txn.gross,
                    ledger_fee=txn.fee,
                    ledger_net=implied_net(txn),
                ),
            )
        )

    label_order = {
        "short_paid": 0,
        "amount_mismatch": 1,
        "fee_mismatch": 2,
        "currency": 3,
        "date_mismatch": 4,
        "duplicate": 5,
        "missing_from_ledger": 6,
        "missing_from_settlement": 7,
    }
    discrepancies.sort(key=lambda item: (label_order.get(item.label, 99), item.label))

    return ReconcileResult(
        matched=matched,
        discrepancies=discrepancies,
        unmatched_settlement=leftover_s,
        unmatched_ledger=leftover_l,
        settlement_rows=len(settlement),
        ledger_rows=len(ledger),
        settings={
            "amount_tolerance": str(money(amount_tolerance) or amount_tolerance),
            "date_tolerance_days": date_tolerance_days,
        },
    )
