from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.matcher import Transaction

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "app" / "samples"


@pytest.fixture(autouse=True)
def isolate_llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "XAI_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "LITELLM_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def sample_settlement() -> str:
    return (SAMPLES / "settlement.csv").read_text(encoding="utf-8")


@pytest.fixture
def sample_ledger() -> str:
    return (SAMPLES / "ledger.csv").read_text(encoding="utf-8")


def txn(
    source: str,
    row_number: int,
    transaction_id: str | None,
    day: str | None,
    gross: str | None,
    fee: str | None = None,
    net: str | None = None,
    currency: str | None = "USD",
    description: str = "",
) -> Transaction:
    return Transaction(
        source=source,
        row_number=row_number,
        transaction_id=transaction_id,
        date=date.fromisoformat(day) if day else None,
        gross=Decimal(gross) if gross is not None else None,
        fee=Decimal(fee) if fee is not None else None,
        net=Decimal(net) if net is not None else None,
        currency=currency,
        description=description,
    )
