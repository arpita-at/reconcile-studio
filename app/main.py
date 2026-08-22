"""FastAPI entrypoint: upload two CSVs, return a reconciliation report."""

from __future__ import annotations

import os
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.explain import configured_model, explain_discrepancies, llm_is_configured
from app.matcher import (
    CsvParseError,
    DEFAULT_AMOUNT_TOLERANCE,
    DEFAULT_DATE_TOLERANCE_DAYS,
    Discrepancy,
    MatchedPair,
    ParseResult,
    Transaction,
    format_money,
    parse_csv,
    reconcile,
)
from app.models import (
    DifferencesOut,
    DiscrepancyOut,
    MatchedPairOut,
    ReconcileReport,
    SummaryOut,
    TransactionOut,
)

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT / "samples"
STATIC = ROOT / "static"

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_ROWS = 20_000

app = FastAPI(
    title="Reconcile Studio",
    description="Match a gateway settlement file to a ledger and explain every discrepancy.",
    version=__version__,
)

if STATIC.exists():
    app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _decode_upload(data: bytes, filename: str) -> str:
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"{filename} is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
        )
    if not data:
        raise HTTPException(status_code=400, detail=f"{filename} is empty.")
    for encoding in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise HTTPException(
        status_code=400,
        detail=f"{filename} is not valid UTF-8 or Windows-1252 text.",
    )


def _parse_or_400(text: str, source: str, filename: str) -> ParseResult:
    try:
        parsed = parse_csv(text, source)
    except CsvParseError as exc:
        raise HTTPException(status_code=400, detail=f"{filename}: {exc}") from exc
    if parsed.row_count > MAX_ROWS:
        raise HTTPException(
            status_code=400,
            detail=f"{filename} has {parsed.row_count} data rows. Max is {MAX_ROWS}.",
        )
    return parsed


def _txn_out(txn: Optional[Transaction]) -> Optional[TransactionOut]:
    if txn is None:
        return None
    return TransactionOut(
        source=txn.source,
        row_number=txn.row_number,
        transaction_id=txn.transaction_id,
        date=txn.date.isoformat() if txn.date else None,
        gross=format_money(txn.gross) if txn.gross is not None else None,
        fee=format_money(txn.fee) if txn.fee is not None else None,
        net=format_money(txn.net) if txn.net is not None else None,
        currency=txn.currency,
        description=txn.description,
    )


def _diffs_out(item) -> DifferencesOut:
    diffs = item.differences
    return DifferencesOut(
        gross_diff=format_money(diffs.gross_diff) if diffs.gross_diff is not None else None,
        fee_diff=format_money(diffs.fee_diff) if diffs.fee_diff is not None else None,
        net_diff=format_money(diffs.net_diff) if diffs.net_diff is not None else None,
        date_diff_days=diffs.date_diff_days,
        settlement_gross=(
            format_money(diffs.settlement_gross) if diffs.settlement_gross is not None else None
        ),
        ledger_gross=format_money(diffs.ledger_gross) if diffs.ledger_gross is not None else None,
        settlement_fee=format_money(diffs.settlement_fee) if diffs.settlement_fee is not None else None,
        ledger_fee=format_money(diffs.ledger_fee) if diffs.ledger_fee is not None else None,
        settlement_net=format_money(diffs.settlement_net) if diffs.settlement_net is not None else None,
        ledger_net=format_money(diffs.ledger_net) if diffs.ledger_net is not None else None,
    )


def _discrepancy_out(item: Discrepancy) -> DiscrepancyOut:
    return DiscrepancyOut(
        label=item.label,
        explanation=item.explanation,
        explanation_source=item.explanation_source,
        match_method=item.match_method,
        settlement=_txn_out(item.settlement),
        ledger=_txn_out(item.ledger),
        differences=_diffs_out(item),
    )


def _matched_out(pair: MatchedPair) -> MatchedPairOut:
    return MatchedPairOut(
        match_method=pair.match_method,
        settlement=_txn_out(pair.settlement),
        ledger=_txn_out(pair.ledger),
        differences=_diffs_out(pair),
    )


def _parse_amount_tolerance(raw: str) -> Decimal:
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise HTTPException(status_code=400, detail="amount_tolerance must be a decimal number.") from exc
    if value < 0:
        raise HTTPException(status_code=400, detail="amount_tolerance must be >= 0.")
    return value


def build_report(
    settlement_text: str,
    ledger_text: str,
    *,
    settlement_name: str,
    ledger_name: str,
    amount_tolerance: Decimal,
    date_tolerance_days: int,
) -> ReconcileReport:
    settlement_parsed = _parse_or_400(settlement_text, "settlement", settlement_name)
    ledger_parsed = _parse_or_400(ledger_text, "ledger", ledger_name)
    result = reconcile(
        settlement_parsed.transactions,
        ledger_parsed.transactions,
        amount_tolerance=amount_tolerance,
        date_tolerance_days=date_tolerance_days,
    )
    explained, llm_used, model = explain_discrepancies(result.discrepancies)
    warnings = [
        f"settlement: {w}" for w in settlement_parsed.warnings
    ] + [f"ledger: {w}" for w in ledger_parsed.warnings]
    return ReconcileReport(
        summary=SummaryOut(
            matched=len(result.matched),
            unmatched=len(result.unmatched_settlement) + len(result.unmatched_ledger),
            unmatched_settlement=len(result.unmatched_settlement),
            unmatched_ledger=len(result.unmatched_ledger),
            discrepancies=len(explained),
            settlement_rows=result.settlement_rows,
            ledger_rows=result.ledger_rows,
        ),
        discrepancies=[_discrepancy_out(item) for item in explained],
        matched=[_matched_out(pair) for pair in result.matched],
        unmatched_settlement=[_txn_out(t) for t in result.unmatched_settlement if t],
        unmatched_ledger=[_txn_out(t) for t in result.unmatched_ledger if t],
        column_maps={
            "settlement": settlement_parsed.column_map,
            "ledger": ledger_parsed.column_map,
        },
        parse_warnings=warnings,
        settings=result.settings,
        llm_used=llm_used,
        llm_model=model if llm_used else (configured_model() if llm_is_configured() else None),
    )


@app.get("/")
def index() -> FileResponse:
    index_path = STATIC / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=500, detail="Frontend is missing.")
    return FileResponse(index_path)


@app.get("/health")
def health() -> dict:
    model = configured_model()
    return {
        "status": "ok",
        "version": __version__,
        "llm_configured": bool(model),
        "llm_model": model,
    }


@app.get("/demo", response_model=ReconcileReport)
def demo(
    date_tolerance_days: int = Query(DEFAULT_DATE_TOLERANCE_DAYS, ge=0, le=30),
    amount_tolerance: str = Query(str(DEFAULT_AMOUNT_TOLERANCE)),
) -> ReconcileReport:
    settlement_path = SAMPLES / "settlement.csv"
    ledger_path = SAMPLES / "ledger.csv"
    if not settlement_path.exists() or not ledger_path.exists():
        raise HTTPException(status_code=500, detail="Sample files are missing.")
    return build_report(
        settlement_path.read_text(encoding="utf-8"),
        ledger_path.read_text(encoding="utf-8"),
        settlement_name="settlement.csv",
        ledger_name="ledger.csv",
        amount_tolerance=_parse_amount_tolerance(amount_tolerance),
        date_tolerance_days=date_tolerance_days,
    )


@app.post("/reconcile", response_model=ReconcileReport)
async def reconcile_files(
    settlement: UploadFile = File(...),
    ledger: UploadFile = File(...),
    date_tolerance_days: int = Query(DEFAULT_DATE_TOLERANCE_DAYS, ge=0, le=30),
    amount_tolerance: str = Query(str(DEFAULT_AMOUNT_TOLERANCE)),
) -> ReconcileReport:
    settlement_bytes = await settlement.read()
    ledger_bytes = await ledger.read()
    settlement_name = settlement.filename or "settlement.csv"
    ledger_name = ledger.filename or "ledger.csv"
    return build_report(
        _decode_upload(settlement_bytes, settlement_name),
        _decode_upload(ledger_bytes, ledger_name),
        settlement_name=settlement_name,
        ledger_name=ledger_name,
        amount_tolerance=_parse_amount_tolerance(amount_tolerance),
        date_tolerance_days=date_tolerance_days,
    )


@app.get("/samples/{name}")
def sample_file(name: str) -> FileResponse:
    allowed = {"settlement.csv", "ledger.csv"}
    if name not in allowed:
        raise HTTPException(status_code=404, detail="Unknown sample.")
    path = SAMPLES / name
    if not path.exists():
        raise HTTPException(status_code=404, detail="Sample file is missing.")
    return FileResponse(path, media_type="text/csv", filename=name)


def run() -> None:
    import uvicorn

    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port)


if __name__ == "__main__":
    run()
