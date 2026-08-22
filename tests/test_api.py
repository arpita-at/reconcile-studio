from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _csv(name: str, body: str) -> tuple[str, BytesIO, str]:
    return (name, BytesIO(body.encode("utf-8")), "text/csv")


def test_health() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["llm_configured"] is False


def test_index_serves_html() -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "Reconcile Studio" in response.text
    assert 'id="demo-btn"' in response.text


def test_demo_report_shape() -> None:
    response = client.get("/demo")
    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"]["matched"] == 5
    assert payload["summary"]["discrepancies"] == 8
    assert payload["summary"]["unmatched_settlement"] == 1
    assert payload["summary"]["unmatched_ledger"] == 1
    labels = {item["label"] for item in payload["discrepancies"]}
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
    assert payload["llm_used"] is False
    for item in payload["discrepancies"]:
        assert item["explanation"]
        assert item["explanation_source"] == "rules"
    short = next(item for item in payload["discrepancies"] if item["label"] == "short_paid")
    assert short["settlement"]["transaction_id"] == "TXN-1005"
    methods = {pair["match_method"] for pair in payload["matched"]}
    assert "transaction_id" in methods
    assert "amount_and_date" in methods


def test_reconcile_upload_matches_demo(sample_settlement: str, sample_ledger: str) -> None:
    response = client.post(
        "/reconcile",
        files={
            "settlement": _csv("settlement.csv", sample_settlement),
            "ledger": _csv("ledger.csv", sample_ledger),
        },
    )
    assert response.status_code == 200
    demo = client.get("/demo").json()
    uploaded = response.json()
    assert uploaded["summary"] == demo["summary"]
    assert [d["label"] for d in uploaded["discrepancies"]] == [
        d["label"] for d in demo["discrepancies"]
    ]


def test_reconcile_rejects_empty_file() -> None:
    response = client.post(
        "/reconcile",
        files={
            "settlement": _csv("settlement.csv", ""),
            "ledger": _csv("ledger.csv", "id,amount\nA,1\n"),
        },
    )
    assert response.status_code == 400
    assert "empty" in response.json()["detail"].lower()


def test_reconcile_rejects_missing_amount_column() -> None:
    response = client.post(
        "/reconcile",
        files={
            "settlement": _csv("settlement.csv", "id,date\nA,2026-03-01\n"),
            "ledger": _csv("ledger.csv", "id,amount\nA,10\n"),
        },
    )
    assert response.status_code == 400
    assert "amount" in response.json()["detail"].lower()


def test_reconcile_rejects_bad_amount_tolerance(sample_settlement: str, sample_ledger: str) -> None:
    response = client.post(
        "/reconcile?amount_tolerance=nope",
        files={
            "settlement": _csv("settlement.csv", sample_settlement),
            "ledger": _csv("ledger.csv", sample_ledger),
        },
    )
    assert response.status_code == 400


def test_reconcile_missing_files() -> None:
    response = client.post("/reconcile")
    assert response.status_code == 422


def test_reconcile_bad_encoding_amount() -> None:
    response = client.post(
        "/reconcile",
        files={
            "settlement": _csv("s.csv", "id,amount\nA,not-a-number\n"),
            "ledger": _csv("l.csv", "id,amount\nA,10\n"),
        },
    )
    assert response.status_code == 400


def test_demo_respects_wider_date_tolerance() -> None:
    tight = client.get("/demo?date_tolerance_days=2").json()
    wide = client.get("/demo?date_tolerance_days=20").json()
    tight_date = [d for d in tight["discrepancies"] if d["label"] == "date_mismatch"]
    wide_date = [d for d in wide["discrepancies"] if d["label"] == "date_mismatch"]
    assert len(tight_date) == 1
    assert len(wide_date) == 0
    assert wide["summary"]["matched"] == tight["summary"]["matched"] + 1


def test_llm_mocked_on_demo(monkeypatch) -> None:
    monkeypatch.setenv("XAI_API_KEY", "dummy-test-key-not-real")

    def fake_call(messages, model, timeout=8):
        body = (
            '[{"index": 0, "explanation": "Mocked model sentence."},'
            ' {"index": 1, "explanation": "Second mocked sentence."}]'
        )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content=body, refusal=None, stop_reason=None),
                )
            ]
        )

    monkeypatch.setattr("app.explain.call_llm", fake_call)
    response = client.get("/demo")
    assert response.status_code == 200
    payload = response.json()
    assert payload["llm_used"] is True
    assert payload["discrepancies"][0]["explanation"] == "Mocked model sentence."
    assert payload["discrepancies"][0]["explanation_source"] == "llm"


def test_llm_refusal_on_reconcile(monkeypatch, sample_settlement: str, sample_ledger: str) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-dummy")

    def fake_call(messages, model, timeout=8):
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="refusal",
                    message=SimpleNamespace(content="", refusal="no", stop_reason="refusal"),
                )
            ]
        )

    monkeypatch.setattr("app.explain.call_llm", fake_call)
    response = client.post(
        "/reconcile",
        files={
            "settlement": _csv("settlement.csv", sample_settlement),
            "ledger": _csv("ledger.csv", sample_ledger),
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["llm_used"] is False
    assert all(item["explanation_source"] == "rules" for item in payload["discrepancies"])


def test_sample_download() -> None:
    response = client.get("/samples/settlement.csv")
    assert response.status_code == 200
    assert b"TXN-1001" in response.content


def test_unknown_sample() -> None:
    response = client.get("/samples/secret.csv")
    assert response.status_code == 404


def test_column_maps_present() -> None:
    payload = client.get("/demo").json()
    assert "gross" in payload["column_maps"]["settlement"]
    assert payload["column_maps"]["ledger"]["gross"] == "amount"


def test_static_css_js() -> None:
    css = client.get("/static/styles.css")
    js = client.get("/static/app.js")
    assert css.status_code == 200
    assert js.status_code == 200
    assert "Reconcile files" in client.get("/").text
