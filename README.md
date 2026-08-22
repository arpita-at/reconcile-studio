# Reconcile Studio

A small web app for settlement reconciliation. Paste two CSVs: a gateway payout report and an internal ledger. The matcher pairs rows and returns a report: clean matches, unmatched items on each side, and every discrepancy with a label and a short explanation.

Matching is deterministic. It does not call a model. Explanations can use an LLM when you set an API key. With no key, the same labels still get clear rule-based sentences.

Sample files are synthetic. There are no real merchants or live payouts in this repo.

## Run it in one command

From this directory, with Python 3.11+:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```

Open http://127.0.0.1:8000. Click **Try the demo** or upload your own CSVs.

Docker:

```bash
docker build -t reconcile-studio .
docker run --rm -p 8000:8000 -e PORT=8000 reconcile-studio
```

Then open http://127.0.0.1:8000.

## Live demo

After this app is published on Railway, put the public URL here so anyone can try the demo without installing anything. Until then, run it locally with the commands above. The in-app **Try the demo** button uses the bundled sample files.

## What you get back

- **Matched pairs:** same transaction id, or the same amount on a date within tolerance.
- **Unmatched:** settlement-only rows and ledger-only rows.
- **Discrepancies:** `short_paid`, `fee_mismatch`, `amount_mismatch`, `currency`, `date_mismatch`, `duplicate`, `missing_from_ledger`, `missing_from_settlement`.

CSV headers are flexible. `amount`, `gross`, `txn_id`, `payout_id`, `ccy`, and similar names are mapped automatically.

## LLM config (optional)

LiteLLM sits behind `app/explain.py`, so any supported provider works. The matcher never uses this path.

| What you set | Model used |
| --- | --- |
| `XAI_API_KEY` | `xai/grok-4.6` (SpaceXAI / xAI) |
| `OPENAI_API_KEY` | `openai/gpt-4o-mini` |
| `ANTHROPIC_API_KEY` | `anthropic/claude-3-5-haiku-latest` |
| `GEMINI_API_KEY` or `GOOGLE_API_KEY` | `gemini/gemini-2.0-flash` |
| `LITELLM_MODEL` | that model name, including local ones such as `ollama/llama3` |

If the model fails, times out, or returns a refusal / safety stop reason, the API still returns the full report with rule-based explanations.

Do not put keys in the frontend. Set them as server environment variables (or a git-ignored `.env` that you export yourself).

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

CI runs the same tests. They mock the LLM and do not open a network connection to a provider.

## Deploy

See [DEPLOY.md](DEPLOY.md). How the matcher works, and why, is in [ARCHITECTURE.md](ARCHITECTURE.md).
