"""Plain-language explanations for discrepancies.

The matcher already labeled each issue. This module only writes the
sentences an analyst reads. If an API key is set, LiteLLM is used so
any provider works. If the model is missing, times out, or refuses,
the same rule-based sentences are returned instead.
"""

from __future__ import annotations

import json
import os
import re
from typing import Optional

from app.matcher import Discrepancy, Transaction, format_money

LLM_TIMEOUT_SECONDS = 8
LLM_MAX_ITEMS = 30


def _id(txn: Optional[Transaction]) -> str:
    if txn is None:
        return "n/a"
    return txn.transaction_id or f"row {txn.row_number}"


def _date(txn: Optional[Transaction]) -> str:
    if txn is None or txn.date is None:
        return "n/a"
    return txn.date.isoformat()


def rule_based_explanation(item: Discrepancy) -> str:
    """Deterministic explanation from the labeled diffs. Always available."""
    s_txn = item.settlement
    l_txn = item.ledger
    diffs = item.differences
    label = item.label

    if label == "short_paid":
        short_by = None
        if diffs.net_diff is not None:
            short_by = abs(diffs.net_diff)
        elif diffs.gross_diff is not None:
            short_by = abs(diffs.gross_diff)
        return (
            f"Settlement {_id(s_txn)} paid net {format_money(diffs.settlement_net)} "
            f"against ledger {_id(l_txn)} expected net {format_money(diffs.ledger_net)}. "
            f"Short by {format_money(short_by)}. "
            f"Gross: settlement {format_money(diffs.settlement_gross)} vs "
            f"ledger {format_money(diffs.ledger_gross)}."
        )

    if label == "fee_mismatch":
        return (
            f"Fees differ for {_id(s_txn)} / {_id(l_txn)}: "
            f"settlement {format_money(diffs.settlement_fee)} vs "
            f"ledger {format_money(diffs.ledger_fee)} "
            f"(difference {format_money(diffs.fee_diff)}). "
            f"Gross amounts are settlement {format_money(diffs.settlement_gross)} and "
            f"ledger {format_money(diffs.ledger_gross)}."
        )

    if label == "amount_mismatch":
        return (
            f"Amounts do not match for {_id(s_txn)} / {_id(l_txn)}. "
            f"Gross: settlement {format_money(diffs.settlement_gross)} vs "
            f"ledger {format_money(diffs.ledger_gross)}. "
            f"Net: settlement {format_money(diffs.settlement_net)} vs "
            f"ledger {format_money(diffs.ledger_net)}."
        )

    if label == "currency":
        s_ccy = s_txn.currency if s_txn else "n/a"
        l_ccy = l_txn.currency if l_txn else "n/a"
        return (
            f"Currency mismatch for {_id(s_txn)} / {_id(l_txn)}: "
            f"settlement {s_ccy} vs ledger {l_ccy}. "
            f"Amounts were not converted. Compare only after FX is applied outside this tool."
        )

    if label == "date_mismatch":
        days = diffs.date_diff_days
        direction = "after" if days is not None and days > 0 else "before"
        gap = abs(days) if days is not None else 0
        return (
            f"IDs match ({_id(s_txn)}) but dates are {gap} day(s) apart: "
            f"settlement {_date(s_txn)} is {direction} ledger {_date(l_txn)}. "
            f"Amounts: settlement {format_money(diffs.settlement_gross)} vs "
            f"ledger {format_money(diffs.ledger_gross)}."
        )

    if label == "duplicate":
        side = "settlement" if s_txn is not None else "ledger"
        txn = s_txn or l_txn
        return (
            f"Duplicate transaction id {_id(txn)} on the {side} file "
            f"(row {txn.row_number if txn else 'n/a'}, date {_date(txn)}, "
            f"amount {format_money(txn.gross if txn else None)}). "
            f"The first copy was paired. This extra copy was not."
        )

    if label == "missing_from_ledger":
        return (
            f"Settlement {_id(s_txn)} dated {_date(s_txn)} for "
            f"{format_money(diffs.settlement_gross)} {s_txn.currency if s_txn and s_txn.currency else ''} "
            f"has no matching ledger row (no shared id, and no amount+date pair within tolerance)."
        ).replace("  ", " ")

    if label == "missing_from_settlement":
        return (
            f"Ledger {_id(l_txn)} dated {_date(l_txn)} for "
            f"{format_money(diffs.ledger_gross)} {l_txn.currency if l_txn and l_txn.currency else ''} "
            f"has no matching settlement row (no shared id, and no amount+date pair within tolerance)."
        ).replace("  ", " ")

    return f"Labeled {label} for {_id(s_txn)} / {_id(l_txn)}."


def _item_payload(index: int, item: Discrepancy) -> dict:
    s_txn = item.settlement
    l_txn = item.ledger
    diffs = item.differences
    return {
        "index": index,
        "label": item.label,
        "match_method": item.match_method,
        "settlement_id": _id(s_txn) if s_txn else None,
        "ledger_id": _id(l_txn) if l_txn else None,
        "settlement_date": _date(s_txn) if s_txn else None,
        "ledger_date": _date(l_txn) if l_txn else None,
        "settlement_gross": format_money(diffs.settlement_gross),
        "ledger_gross": format_money(diffs.ledger_gross),
        "settlement_fee": format_money(diffs.settlement_fee),
        "ledger_fee": format_money(diffs.ledger_fee),
        "settlement_net": format_money(diffs.settlement_net),
        "ledger_net": format_money(diffs.ledger_net),
        "gross_diff": format_money(diffs.gross_diff),
        "fee_diff": format_money(diffs.fee_diff),
        "net_diff": format_money(diffs.net_diff),
        "date_diff_days": diffs.date_diff_days,
        "settlement_currency": s_txn.currency if s_txn else None,
        "ledger_currency": l_txn.currency if l_txn else None,
        "rule_explanation": item.explanation,
    }


def configured_model() -> Optional[str]:
    """Pick a LiteLLM model from env. None means stay on rule-based text."""
    explicit = os.environ.get("LITELLM_MODEL", "").strip()
    if os.environ.get("XAI_API_KEY"):
        return explicit or "xai/grok-4.6"
    if os.environ.get("OPENAI_API_KEY"):
        return explicit or "openai/gpt-4o-mini"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return explicit or "anthropic/claude-3-5-haiku-latest"
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        return explicit or "gemini/gemini-2.0-flash"
    if explicit:
        return explicit
    return None


def llm_is_configured() -> bool:
    return configured_model() is not None


def _is_refusal(response: object) -> bool:
    """Treat provider refusal / safety stop reasons as a failed explanation."""
    choices = getattr(response, "choices", None) or []
    if not choices:
        return False
    choice = choices[0]
    finish = str(getattr(choice, "finish_reason", "") or "").lower()
    if finish in {"refusal", "content_filter", "safety"}:
        return True
    message = getattr(choice, "message", None)
    if message is None:
        return False
    if getattr(message, "refusal", None):
        return True
    stop = str(getattr(message, "stop_reason", None) or "").lower()
    if stop in {"refusal", "content_filter", "safety"}:
        return True
    return False


def _message_text(response: object) -> str:
    choices = getattr(response, "choices", None) or []
    if not choices:
        return ""
    message = getattr(choices[0], "message", None)
    content = getattr(message, "content", None) if message is not None else None
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("text"):
                parts.append(str(part["text"]))
            else:
                text = getattr(part, "text", None)
                if text:
                    parts.append(str(text))
        return "".join(parts)
    return str(content)


def _extract_json_array(text: str) -> list:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
            return parsed["items"]
    except json.JSONDecodeError:
        pass
    match = re.search(r"\[.*\]", stripped, flags=re.DOTALL)
    if not match:
        raise ValueError("Model response was not a JSON array.")
    parsed = json.loads(match.group(0))
    if not isinstance(parsed, list):
        raise ValueError("Model response was not a JSON array.")
    return parsed


def call_llm(messages: list[dict], model: str, timeout: int = LLM_TIMEOUT_SECONDS) -> object:
    """Thin wrapper around litellm.completion so tests can mock one name."""
    import litellm

    return litellm.completion(
        model=model,
        messages=messages,
        timeout=timeout,
        temperature=0,
    )


def _llm_explanations(items: list[Discrepancy], model: str) -> Optional[dict[int, str]]:
    payload = [_item_payload(i, item) for i, item in enumerate(items)]
    user_content = (
        "Explain each settlement discrepancy for an operations analyst.\n"
        "Write 1-3 sentences per item. Use the exact numbers given. "
        "Do not invent FX rates, causes, or fees that are not in the data. "
        "Do not give legal or accounting advice.\n"
        'Return JSON only: an array of objects {"index": <int>, "explanation": "<text>"}.\n\n'
        f"{json.dumps(payload)}"
    )
    messages = [
        {
            "role": "system",
            "content": (
                "You write short, factual explanations of payment reconciliation diffs. "
                "Output JSON only."
            ),
        },
        {"role": "user", "content": user_content},
    ]
    response = call_llm(messages, model=model)
    if _is_refusal(response):
        return None
    parsed = _extract_json_array(_message_text(response))
    out: dict[int, str] = {}
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        try:
            index = int(entry.get("index"))
        except (TypeError, ValueError):
            continue
        text = str(entry.get("explanation") or "").strip()
        if text:
            out[index] = text
    return out


def explain_discrepancies(
    items: list[Discrepancy],
    *,
    use_llm: Optional[bool] = None,
) -> tuple[list[Discrepancy], bool, Optional[str]]:
    """Fill explanation fields. Returns (items, llm_used, model_name)."""
    for item in items:
        item.explanation = rule_based_explanation(item)
        item.explanation_source = "rules"

    model = configured_model()
    should_call = use_llm if use_llm is not None else model is not None
    if not should_call or not model or not items:
        return items, False, model if should_call else None

    window = items[:LLM_MAX_ITEMS]
    try:
        mapping = _llm_explanations(window, model)
    except Exception:
        return items, False, model

    if mapping is None:
        return items, False, model

    used = False
    for index, item in enumerate(window):
        text = mapping.get(index)
        if text:
            item.explanation = text
            item.explanation_source = "llm"
            used = True
    return items, used, model


def _compact_discrepancy(item: dict) -> dict:
    settlement = item.get("settlement") if isinstance(item.get("settlement"), dict) else {}
    ledger = item.get("ledger") if isinstance(item.get("ledger"), dict) else {}
    diffs = item.get("differences") if isinstance(item.get("differences"), dict) else {}
    return {
        "label": item.get("label"),
        "explanation": item.get("explanation"),
        "settlement_id": settlement.get("transaction_id") or settlement.get("row_number"),
        "ledger_id": ledger.get("transaction_id") or ledger.get("row_number"),
        "settlement_gross": diffs.get("settlement_gross") or settlement.get("gross"),
        "ledger_gross": diffs.get("ledger_gross") or ledger.get("gross"),
        "net_diff": diffs.get("net_diff"),
        "fee_diff": diffs.get("fee_diff"),
    }


def rule_based_followup(question: str, discrepancies: list[dict], summary: Optional[dict]) -> str:
    """Answer from the report already on screen. No model required."""
    summary = summary or {}
    q = question.lower()
    hits: list[dict] = []
    for item in discrepancies:
        if not isinstance(item, dict):
            continue
        compact = _compact_discrepancy(item)
        haystack = " ".join(
            str(part).lower()
            for part in (
                compact.get("label"),
                str(compact.get("label") or "").replace("_", " "),
                compact.get("settlement_id"),
                compact.get("ledger_id"),
                compact.get("explanation"),
            )
            if part is not None
        )
        if compact.get("settlement_id") and str(compact["settlement_id"]).lower() in q:
            hits.append(compact)
        elif compact.get("ledger_id") and str(compact["ledger_id"]).lower() in q:
            hits.append(compact)
        elif haystack and any(token in haystack for token in q.split() if len(token) > 3):
            label = str(compact.get("label") or "").replace("_", " ")
            if label and label in q:
                hits.append(compact)

    if hits:
        lines = []
        for item in hits[:5]:
            label = str(item.get("label") or "issue").replace("_", " ")
            text = str(item.get("explanation") or "").strip() or "No explanation on this row."
            lines.append(f"{label.capitalize()}: {text}")
        return " ".join(lines)

    matched = summary.get("matched")
    discs = summary.get("discrepancies")
    rate = summary.get("match_rate")
    net = summary.get("net_difference")
    bits = []
    if matched is not None and discs is not None:
        bits.append(f"This run has {matched} clean matches and {discs} issues held for review.")
    if rate is not None:
        bits.append(f"Match rate is {rate}%.")
    if net is not None:
        bits.append(f"Net difference is {net}.")
    if not bits:
        return "No report context was sent with that question. Run a reconciliation first."
    bits.append("Ask about a transaction id or a label such as short paid to get the row-level text.")
    return " ".join(bits)


def answer_followup(
    question: str,
    discrepancies: list[dict],
    summary: Optional[dict] = None,
) -> tuple[str, bool, Optional[str]]:
    """Answer a follow-up about an existing report. Rules first, model optional."""
    local = rule_based_followup(question, discrepancies, summary)
    model = configured_model()
    if not model:
        return local, False, None

    compact = [_compact_discrepancy(item) for item in discrepancies[:LLM_MAX_ITEMS] if isinstance(item, dict)]
    user_content = (
        "Answer a follow-up question about a settlement reconciliation that is already computed.\n"
        "Use only the JSON context. If the answer is not in the context, say so.\n"
        "Do not invent FX rates, causes, or fees. Do not give legal or accounting advice.\n"
        "Write 2-6 short factual sentences.\n\n"
        f"Question: {question}\n"
        f"Summary: {json.dumps(summary or {})}\n"
        f"Discrepancies: {json.dumps(compact)}"
    )
    messages = [
        {
            "role": "system",
            "content": (
                "You answer questions about a payment reconciliation report. "
                "Use only the supplied JSON. Be concise."
            ),
        },
        {"role": "user", "content": user_content},
    ]
    try:
        response = call_llm(messages, model=model)
    except Exception:
        return local, False, model
    if _is_refusal(response):
        return local, False, model
    text = _message_text(response).strip()
    if not text:
        return local, False, model
    return text, True, model
