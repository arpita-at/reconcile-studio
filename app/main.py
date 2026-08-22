"""FastAPI entrypoint: upload two CSVs, return a reconciliation report."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.explain import (
    answer_followup,
    configured_model,
    explain_discrepancies,
    llm_is_configured,
)
from app.matcher import (
    CsvParseError,
    DEFAULT_AMOUNT_TOLERANCE,
    DEFAULT_DATE_TOLERANCE_DAYS,
    Discrepancy,
    MatchedPair,
    ParseResult,
    Transaction,
    comparable_amount,
    format_money,
    money,
    parse_csv,
    reconcile,
)
from app.models import (
    AskIn,
    AskOut,
    AuditEventOut,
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

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

LABEL_WORDS = {
    "short_paid": "short paid",
    "amount_mismatch": "amount mismatch",
    "fee_mismatch": "fee mismatch",
    "currency": "currency",
    "date_mismatch": "date mismatch",
    "duplicate": "duplicate",
    "missing_from_ledger": "missing from ledger",
    "missing_from_settlement": "missing from settlement",
}

LABEL_ORDER = (
    "short_paid",
    "amount_mismatch",
    "fee_mismatch",
    "currency",
    "date_mismatch",
    "duplicate",
    "missing_from_ledger",
    "missing_from_settlement",
)

app = FastAPI(
    title="Reconcile Studio",
    description="Match a gateway settlement file to a ledger and explain every discrepancy.",
    version=__version__,
)

if STATIC.exists():
    app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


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


def _error_detail(exc: HTTPException) -> str:
    if isinstance(exc.detail, str):
        return exc.detail
    return "Reconcile failed."


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def _label_counts(items: list[Discrepancy]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        counts[item.label] = counts.get(item.label, 0) + 1
    return {key: counts[key] for key in LABEL_ORDER if key in counts}


def _pretty_counts(counts: dict[str, int]) -> str:
    if not counts:
        return "none"
    return ", ".join(f"{LABEL_WORDS.get(key, key)} ({n})" for key, n in counts.items())


def _column_summary(column_map: dict[str, str]) -> str:
    if not column_map:
        return "no mapped columns"
    parts = []
    for canon, original in column_map.items():
        if canon == original.replace(" ", "_").lower():
            parts.append(canon)
        else:
            parts.append(f"{canon} from {original}")
    return ", ".join(parts)


def _match_rate(matched: int, discrepancies: int) -> str:
    total = matched + discrepancies
    if total <= 0:
        return "0.0"
    return f"{(matched / total) * 100:.1f}"


def _net_difference(result) -> str:
    total = Decimal("0.00")
    for pair in result.matched:
        diffs = pair.differences
        if diffs.net_diff is not None:
            total += diffs.net_diff
        elif diffs.gross_diff is not None:
            total += diffs.gross_diff
    for item in result.discrepancies:
        diffs = item.differences
        if diffs.net_diff is not None:
            total += diffs.net_diff
        elif diffs.gross_diff is not None:
            total += diffs.gross_diff
        elif item.settlement is not None:
            amount = comparable_amount(item.settlement)
            if amount is not None:
                total += amount
        elif item.ledger is not None:
            amount = comparable_amount(item.ledger)
            if amount is not None:
                total -= amount
    return format_money(money(total) or total)


def _pair_counts(result) -> tuple[int, int, int, int]:
    id_clean = sum(1 for pair in result.matched if pair.match_method == "transaction_id")
    amt_clean = sum(1 for pair in result.matched if pair.match_method == "amount_and_date")
    id_flagged = sum(
        1
        for item in result.discrepancies
        if item.match_method == "transaction_id" and item.label != "duplicate"
    )
    amt_flagged = sum(1 for item in result.discrepancies if item.match_method == "amount_and_date")
    return id_clean + id_flagged, amt_clean + amt_flagged, id_clean, amt_clean


def iter_pipeline(
    settlement_text: str,
    ledger_text: str,
    *,
    settlement_name: str,
    ledger_name: str,
    amount_tolerance: Decimal,
    date_tolerance_days: int,
) -> Iterator[tuple[str, Any]]:
    """Yield (event, payload) as the recon runs. Last event is ('report', ReconcileReport)."""
    audit: list[AuditEventOut] = []

    def note(stage: str, action: str) -> None:
        audit.append(AuditEventOut(timestamp=_now(), stage=stage, action=action))

    yield "stage", {"id": "read", "status": "running"}
    settlement_parsed = _parse_or_400(settlement_text, "settlement", settlement_name)
    ledger_parsed = _parse_or_400(ledger_text, "ledger", ledger_name)
    yield "stage", {
        "id": "read",
        "status": "done",
        "settlement_rows": settlement_parsed.row_count,
        "ledger_rows": ledger_parsed.row_count,
        "settlement_name": settlement_name,
        "ledger_name": ledger_name,
    }
    note(
        "read",
        f"Parsed {settlement_name}: {settlement_parsed.row_count} rows. "
        f"Columns: {_column_summary(settlement_parsed.column_map)}.",
    )
    note(
        "read",
        f"Parsed {ledger_name}: {ledger_parsed.row_count} rows. "
        f"Columns: {_column_summary(ledger_parsed.column_map)}.",
    )
    for warning in settlement_parsed.warnings:
        note("read", f"Settlement warning: {warning}")
    for warning in ledger_parsed.warnings:
        note("read", f"Ledger warning: {warning}")

    yield "stage", {"id": "match", "status": "running"}
    result = reconcile(
        settlement_parsed.transactions,
        ledger_parsed.transactions,
        amount_tolerance=amount_tolerance,
        date_tolerance_days=date_tolerance_days,
    )
    id_pairs, amt_pairs, id_clean, amt_clean = _pair_counts(result)
    yield "stage", {
        "id": "match",
        "status": "done",
        "matched": len(result.matched),
        "by_id": id_pairs,
        "by_amount_date": amt_pairs,
    }
    note(
        "match",
        f"Paired {id_pairs} row(s) by transaction id and {amt_pairs} row(s) by amount and date. "
        f"{len(result.matched)} pair(s) matched cleanly ({id_clean} by id, {amt_clean} by amount and date).",
    )

    counts = _label_counts(result.discrepancies)
    yield "stage", {"id": "analyze", "status": "running"}
    yield "stage", {
        "id": "analyze",
        "status": "done",
        "discrepancies": len(result.discrepancies),
        "unmatched": len(result.unmatched_settlement) + len(result.unmatched_ledger),
        "labels": counts,
    }
    if result.discrepancies:
        note(
            "analyze",
            f"Flagged {len(result.discrepancies)} discrepancies: {_pretty_counts(counts)}. "
            "None of these were auto-resolved.",
        )
    else:
        note("analyze", "No discrepancies. Every paired row matched within tolerance.")

    llm_configured = llm_is_configured()
    yield "stage", {
        "id": "explain",
        "status": "running",
        "llm_configured": llm_configured,
        "count": len(result.discrepancies),
    }
    explained, llm_used, model = explain_discrepancies(result.discrepancies)
    yield "stage", {
        "id": "explain",
        "status": "done",
        "llm_used": llm_used,
        "llm_model": model if llm_used else (configured_model() if llm_configured else None),
        "llm_configured": llm_configured,
        "count": len(explained),
        "fallback": bool(llm_configured and not llm_used and explained),
    }
    note("explain", f"Wrote rule-based explanations for {len(explained)} issue(s).")
    if llm_used:
        note("explain", f"Model layer rewrote explanations using {model}.")
    elif llm_configured:
        note(
            "explain",
            "Model layer did not return explanations. Kept rule-based sentences. "
            "Matcher output is unchanged.",
        )
    else:
        note("explain", "No model key configured. Rule-based sentences are the final text.")

    match_rate = _match_rate(len(result.matched), len(explained))
    net_difference = _net_difference(result)
    note(
        "report",
        f"Match rate {match_rate}%. {len(result.matched)} clean pairs, "
        f"{len(explained)} issues held for review. Net difference {net_difference}.",
    )

    warnings = [f"settlement: {w}" for w in settlement_parsed.warnings] + [
        f"ledger: {w}" for w in ledger_parsed.warnings
    ]
    report = ReconcileReport(
        summary=SummaryOut(
            matched=len(result.matched),
            unmatched=len(result.unmatched_settlement) + len(result.unmatched_ledger),
            unmatched_settlement=len(result.unmatched_settlement),
            unmatched_ledger=len(result.unmatched_ledger),
            discrepancies=len(explained),
            settlement_rows=result.settlement_rows,
            ledger_rows=result.ledger_rows,
            match_rate=match_rate,
            net_difference=net_difference,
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
        audit_trail=audit,
    )
    yield "report", report


def build_report(
    settlement_text: str,
    ledger_text: str,
    *,
    settlement_name: str,
    ledger_name: str,
    amount_tolerance: Decimal,
    date_tolerance_days: int,
) -> ReconcileReport:
    report = None
    for event, payload in iter_pipeline(
        settlement_text,
        ledger_text,
        settlement_name=settlement_name,
        ledger_name=ledger_name,
        amount_tolerance=amount_tolerance,
        date_tolerance_days=date_tolerance_days,
    ):
        if event == "report":
            report = payload
    if report is None:
        raise HTTPException(status_code=500, detail="Reconciliation did not produce a report.")
    return report


def stream_events(
    settlement_text: str,
    ledger_text: str,
    *,
    settlement_name: str,
    ledger_name: str,
    amount_tolerance: Decimal,
    date_tolerance_days: int,
):
    try:
        for event, payload in iter_pipeline(
            settlement_text,
            ledger_text,
            settlement_name=settlement_name,
            ledger_name=ledger_name,
            amount_tolerance=amount_tolerance,
            date_tolerance_days=date_tolerance_days,
        ):
            if event == "report":
                yield _sse("report", payload.model_dump(mode="json"))
            else:
                yield _sse(event, payload)
    except HTTPException as exc:
        yield _sse("error", {"detail": _error_detail(exc), "status": exc.status_code})
    except Exception:
        yield _sse(
            "error",
            {
                "detail": "Reconciliation failed. Check that both files are CSVs with an amount column.",
                "status": 500,
            },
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


@app.get("/demo/stream")
def demo_stream(
    date_tolerance_days: int = Query(DEFAULT_DATE_TOLERANCE_DAYS, ge=0, le=30),
    amount_tolerance: str = Query(str(DEFAULT_AMOUNT_TOLERANCE)),
) -> StreamingResponse:
    settlement_path = SAMPLES / "settlement.csv"
    ledger_path = SAMPLES / "ledger.csv"
    if not settlement_path.exists() or not ledger_path.exists():
        raise HTTPException(status_code=500, detail="Sample files are missing.")
    amount = _parse_amount_tolerance(amount_tolerance)
    return StreamingResponse(
        stream_events(
            settlement_path.read_text(encoding="utf-8"),
            ledger_path.read_text(encoding="utf-8"),
            settlement_name="settlement.csv",
            ledger_name="ledger.csv",
            amount_tolerance=amount,
            date_tolerance_days=date_tolerance_days,
        ),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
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


@app.post("/reconcile/stream")
async def reconcile_stream(
    settlement: UploadFile = File(...),
    ledger: UploadFile = File(...),
    date_tolerance_days: int = Query(DEFAULT_DATE_TOLERANCE_DAYS, ge=0, le=30),
    amount_tolerance: str = Query(str(DEFAULT_AMOUNT_TOLERANCE)),
) -> StreamingResponse:
    settlement_bytes = await settlement.read()
    ledger_bytes = await ledger.read()
    settlement_name = settlement.filename or "settlement.csv"
    ledger_name = ledger.filename or "ledger.csv"
    amount = _parse_amount_tolerance(amount_tolerance)

    def generate():
        try:
            settlement_text = _decode_upload(settlement_bytes, settlement_name)
            ledger_text = _decode_upload(ledger_bytes, ledger_name)
        except HTTPException as exc:
            yield _sse("stage", {"id": "read", "status": "running"})
            yield _sse("error", {"detail": _error_detail(exc), "status": exc.status_code})
            return
        yield from stream_events(
            settlement_text,
            ledger_text,
            settlement_name=settlement_name,
            ledger_name=ledger_name,
            amount_tolerance=amount,
            date_tolerance_days=date_tolerance_days,
        )

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@app.post("/ask", response_model=AskOut)
def ask(body: AskIn) -> AskOut:
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Ask a question about this reconciliation.")
    discrepancies = body.discrepancies[:30]
    answer, used, model = answer_followup(question, discrepancies, body.summary)
    return AskOut(answer=answer, llm_used=used, llm_model=model)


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
