from __future__ import annotations

import json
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


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        event = "message"
        data = None
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data = json.loads(line.split(":", 1)[1].strip())
        if data is not None:
            events.append((event, data))
    return events


def test_demo_includes_audit_trail_and_match_rate() -> None:
    payload = client.get("/demo").json()
    assert payload["summary"]["match_rate"] == "38.5"
    assert payload["summary"]["net_difference"]
    assert len(payload["audit_trail"]) >= 6
    stages = {item["stage"] for item in payload["audit_trail"]}
    assert {"read", "match", "analyze", "explain", "report"} <= stages
    for item in payload["audit_trail"]:
        assert item["timestamp"]
        assert item["action"]


def test_demo_stream_emits_stages_and_report() -> None:
    response = client.get("/demo/stream")
    assert response.status_code == 200
    assert "text/event-stream" in response.headers["content-type"]
    events = _parse_sse(response.text)
    names = [name for name, _ in events]
    assert "stage" in names
    assert "report" in names
    assert "error" not in names
    stage_ids = [data["id"] for name, data in events if name == "stage"]
    assert stage_ids[0] == "read"
    assert "match" in stage_ids
    assert "analyze" in stage_ids
    assert "explain" in stage_ids
    report = next(data for name, data in events if name == "report")
    assert report["summary"]["matched"] == 5
    assert report["summary"]["discrepancies"] == 8
    assert report["audit_trail"]


def test_reconcile_stream_matches_demo(sample_settlement: str, sample_ledger: str) -> None:
    response = client.post(
        "/reconcile/stream",
        files={
            "settlement": _csv("settlement.csv", sample_settlement),
            "ledger": _csv("ledger.csv", sample_ledger),
        },
    )
    assert response.status_code == 200
    events = _parse_sse(response.text)
    report = next(data for name, data in events if name == "report")
    demo = client.get("/demo").json()
    assert report["summary"] == demo["summary"]


def test_reconcile_stream_empty_file_is_calm_error() -> None:
    response = client.post(
        "/reconcile/stream",
        files={
            "settlement": _csv("settlement.csv", ""),
            "ledger": _csv("ledger.csv", "id,amount\nA,1\n"),
        },
    )
    assert response.status_code == 200
    events = _parse_sse(response.text)
    assert any(name == "error" for name, _ in events)
    assert not any(name == "report" for name, _ in events)
    error = next(data for name, data in events if name == "error")
    assert "empty" in error["detail"].lower()
    assert "traceback" not in error["detail"].lower()


def test_reconcile_stream_missing_amount_column() -> None:
    response = client.post(
        "/reconcile/stream",
        files={
            "settlement": _csv("settlement.csv", "id,date\nA,2026-03-01\n"),
            "ledger": _csv("ledger.csv", "id,amount\nA,10\n"),
        },
    )
    assert response.status_code == 200
    events = _parse_sse(response.text)
    error = next(data for name, data in events if name == "error")
    assert "amount" in error["detail"].lower()


def test_ask_without_llm_uses_report() -> None:
    demo = client.get("/demo").json()
    response = client.post(
        "/ask",
        json={
            "question": "Why is TXN-1005 short paid?",
            "summary": demo["summary"],
            "discrepancies": demo["discrepancies"],
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["llm_used"] is False
    assert "TXN-1005" in payload["answer"] or "116.52" in payload["answer"] or "short" in payload["answer"].lower()


def test_ask_rejects_empty_question() -> None:
    response = client.post("/ask", json={"question": "   ", "summary": {}, "discrepancies": []})
    assert response.status_code == 400


def test_index_has_agent_timeline() -> None:
    text = client.get("/").text
    assert 'id="timeline"' in text
    assert 'id="audit"' in text
    assert "Run the demo" in text
