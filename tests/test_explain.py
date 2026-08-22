from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from app.explain import (
    _extract_json_array,
    _is_refusal,
    answer_followup,
    configured_model,
    explain_discrepancies,
    rule_based_explanation,
    rule_based_followup,
)
from app.matcher import Discrepancy, Differences, reconcile
from tests.conftest import txn


def _short_paid() -> Discrepancy:
    settlement = txn("settlement", 2, "TXN-5", "2026-03-03", "120.00", "3.48", "116.52")
    ledger = txn("ledger", 2, "TXN-5", "2026-03-03", "130.00", "3.48")
    result = reconcile([settlement], [ledger])
    return result.discrepancies[0]


def test_rule_based_short_paid_uses_numbers() -> None:
    text = rule_based_explanation(_short_paid())
    assert "116.52" in text
    assert "130.00" in text or "126.52" in text
    assert "Short by" in text


def test_rule_based_each_label() -> None:
    cases = [
        (
            "fee_mismatch",
            txn("settlement", 2, "A", "2026-03-02", "75.00", "2.18", "72.82"),
            txn("ledger", 2, "A", "2026-03-02", "75.00", "2.50"),
            "Fees differ",
        ),
        (
            "currency",
            txn("settlement", 2, "B", "2026-03-03", "80.00", currency="EUR"),
            txn("ledger", 2, "B", "2026-03-03", "80.00", currency="USD"),
            "EUR",
        ),
        (
            "date_mismatch",
            txn("settlement", 2, "C", "2026-03-01", "40.00"),
            txn("ledger", 2, "C", "2026-03-12", "40.00"),
            "day",
        ),
        (
            "amount_mismatch",
            txn("settlement", 2, "D", "2026-03-06", "55.00"),
            txn("ledger", 2, "D", "2026-03-06", "50.00"),
            "55.00",
        ),
    ]
    for label, s_txn, l_txn, needle in cases:
        item = reconcile([s_txn], [l_txn]).discrepancies[0]
        assert item.label == label
        text = rule_based_explanation(item)
        assert needle in text


def test_rule_based_duplicate_and_missing() -> None:
    dup = Discrepancy(
        label="duplicate",
        settlement=txn("settlement", 4, "TXN-7", "2026-03-04", "45.00"),
        ledger=None,
        differences=Differences(settlement_gross=Decimal("45.00")),
        match_method="transaction_id",
    )
    assert "Duplicate" in rule_based_explanation(dup)

    missing_ledger = Discrepancy(
        label="missing_from_ledger",
        settlement=txn("settlement", 2, "TXN-2001", "2026-03-05", "99.00"),
        ledger=None,
        differences=Differences(settlement_gross=Decimal("99.00")),
    )
    assert "no matching ledger" in rule_based_explanation(missing_ledger)

    missing_settlement = Discrepancy(
        label="missing_from_settlement",
        settlement=None,
        ledger=txn("ledger", 2, "TXN-3001", "2026-03-05", "60.00"),
        differences=Differences(ledger_gross=Decimal("60.00")),
    )
    assert "no matching settlement" in rule_based_explanation(missing_settlement)


def test_no_api_key_stays_on_rules() -> None:
    assert configured_model() is None
    items, used, model = explain_discrepancies([_short_paid()])
    assert used is False
    assert model is None
    assert items[0].explanation_source == "rules"
    assert "Short by" in items[0].explanation


def test_llm_success_replaces_text(monkeypatch) -> None:
    monkeypatch.setenv("XAI_API_KEY", "dummy-test-key-not-real")
    assert configured_model() == "xai/grok-4.6"

    def fake_call(messages, model, timeout=8):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(
                        content='[{"index": 0, "explanation": "Gateway paid 10 less than the books."}]',
                        refusal=None,
                        stop_reason=None,
                    ),
                )
            ]
        )

    monkeypatch.setattr("app.explain.call_llm", fake_call)
    items, used, model = explain_discrepancies([_short_paid()])
    assert used is True
    assert model == "xai/grok-4.6"
    assert items[0].explanation_source == "llm"
    assert items[0].explanation == "Gateway paid 10 less than the books."


def test_llm_refusal_falls_back(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")

    def fake_call(messages, model, timeout=8):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="refusal",
                    message=SimpleNamespace(content="", refusal="refused", stop_reason="refusal"),
                )
            ]
        )

    monkeypatch.setattr("app.explain.call_llm", fake_call)
    items, used, model = explain_discrepancies([_short_paid()])
    assert used is False
    assert model == "openai/gpt-4o-mini"
    assert items[0].explanation_source == "rules"
    assert "Short by" in items[0].explanation


def test_content_filter_is_refusal() -> None:
    response = SimpleNamespace(
        choices=[SimpleNamespace(finish_reason="content_filter", message=SimpleNamespace(content="no"))]
    )
    assert _is_refusal(response) is True


def test_llm_exception_falls_back(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "dummy-anthropic")

    def boom(messages, model, timeout=8):
        raise RuntimeError("network blocked")

    monkeypatch.setattr("app.explain.call_llm", boom)
    items, used, _model = explain_discrepancies([_short_paid()])
    assert used is False
    assert items[0].explanation_source == "rules"


def test_use_llm_false_skips_model(monkeypatch) -> None:
    monkeypatch.setenv("XAI_API_KEY", "dummy-test-key-not-real")
    called = {"n": 0}

    def fake_call(messages, model, timeout=8):
        called["n"] += 1
        raise AssertionError("should not be called")

    monkeypatch.setattr("app.explain.call_llm", fake_call)
    items, used, _model = explain_discrepancies([_short_paid()], use_llm=False)
    assert used is False
    assert called["n"] == 0
    assert items[0].explanation_source == "rules"


def test_extract_json_from_fenced_block() -> None:
    text = '```json\n[{"index": 1, "explanation": "ok"}]\n```'
    parsed = _extract_json_array(text)
    assert parsed[0]["index"] == 1


def test_gemini_model_default(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini")
    assert configured_model() == "gemini/gemini-2.0-flash"


def test_explicit_model_with_local_name(monkeypatch) -> None:
    monkeypatch.setenv("LITELLM_MODEL", "ollama/llama3")
    assert configured_model() == "ollama/llama3"


def test_rule_based_followup_finds_transaction() -> None:
    text = rule_based_followup(
        "Why is TXN-1005 short paid?",
        [
            {
                "label": "short_paid",
                "explanation": "Short by 10.00.",
                "settlement": {"transaction_id": "TXN-1005"},
            }
        ],
        {"matched": 5, "discrepancies": 8, "match_rate": "38.5"},
    )
    assert "10.00" in text


def test_answer_followup_without_key_stays_local() -> None:
    answer, used, model = answer_followup(
        "What is the match rate?",
        [],
        {"matched": 5, "discrepancies": 8, "match_rate": "38.5"},
    )
    assert used is False
    assert model is None
    assert "38.5" in answer


def test_answer_followup_llm_failure_falls_back(monkeypatch) -> None:
    monkeypatch.setenv("XAI_API_KEY", "dummy-test-key-not-real")

    def boom(messages, model, timeout=8):
        raise RuntimeError("network blocked")

    monkeypatch.setattr("app.explain.call_llm", boom)
    answer, used, model = answer_followup(
        "Summarize this run",
        [],
        {"matched": 5, "discrepancies": 8, "match_rate": "38.5"},
    )
    assert used is False
    assert model == "xai/grok-4.6"
    assert "5" in answer
