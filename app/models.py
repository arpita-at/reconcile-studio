"""API schema for reconciliation reports."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


class TransactionOut(BaseModel):
    source: str
    row_number: int
    transaction_id: Optional[str] = None
    date: Optional[str] = None
    gross: Optional[str] = None
    fee: Optional[str] = None
    net: Optional[str] = None
    currency: Optional[str] = None
    description: str = ""


class DifferencesOut(BaseModel):
    gross_diff: Optional[str] = None
    fee_diff: Optional[str] = None
    net_diff: Optional[str] = None
    date_diff_days: Optional[int] = None
    settlement_gross: Optional[str] = None
    ledger_gross: Optional[str] = None
    settlement_fee: Optional[str] = None
    ledger_fee: Optional[str] = None
    settlement_net: Optional[str] = None
    ledger_net: Optional[str] = None


class DiscrepancyOut(BaseModel):
    label: str
    explanation: str
    explanation_source: str
    match_method: Optional[str] = None
    settlement: Optional[TransactionOut] = None
    ledger: Optional[TransactionOut] = None
    differences: DifferencesOut = Field(default_factory=DifferencesOut)


class MatchedPairOut(BaseModel):
    match_method: str
    settlement: TransactionOut
    ledger: TransactionOut
    differences: DifferencesOut = Field(default_factory=DifferencesOut)


class SummaryOut(BaseModel):
    matched: int
    unmatched: int
    unmatched_settlement: int
    unmatched_ledger: int
    discrepancies: int
    settlement_rows: int
    ledger_rows: int


class ReconcileReport(BaseModel):
    summary: SummaryOut
    discrepancies: list[DiscrepancyOut]
    matched: list[MatchedPairOut]
    unmatched_settlement: list[TransactionOut]
    unmatched_ledger: list[TransactionOut]
    column_maps: dict[str, dict[str, str]]
    parse_warnings: list[str] = Field(default_factory=list)
    settings: dict[str, Any]
    llm_used: bool
    llm_model: Optional[str] = None
