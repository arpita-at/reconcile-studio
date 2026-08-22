# Architecture

Reconcile Studio is a browser app that compares a gateway settlement CSV to an internal ledger CSV. The interesting work is a small, testable matching engine. The web layer is a thin adapter around that engine.

## Pieces

| Path | Role |
| --- | --- |
| `app/matcher.py` | Parse CSVs, pair rows, compute money diffs, assign labels. Pure Python. |
| `app/explain.py` | Turn a labeled discrepancy into a sentence. Rules first, LiteLLM optional. |
| `app/models.py` | JSON shape returned to the browser. |
| `app/main.py` | FastAPI: `/`, `/health`, `/demo`, `POST /reconcile`. |
| `app/static/` | One HTML page, CSS, and vanilla JS. No build step. |
| `app/samples/` | Synthetic settlement and ledger files with one example of each label. |

There is no database, queue, or background worker. One request in, one JSON report out.

## Request flow

1. The browser posts two files to `/reconcile`, or calls `/demo` which reads the sample CSVs from disk.
2. `main.py` decodes the bytes (UTF-8 with BOM, then UTF-8, then Windows-1252), rejects empty or oversized uploads, and calls `parse_csv`.
3. `reconcile()` pairs rows and returns dataclasses: matched pairs, discrepancies, unmatched leftovers.
4. `explain_discrepancies()` writes a sentence on each discrepancy. If a provider key is set it may ask LiteLLM; otherwise it keeps the rule text.
5. The dataclasses are mapped to Pydantic models and returned as JSON.
6. The page renders a summary bar, a filterable discrepancy table, and a collapsed list of clean matches.

Matching does not wait on the model. If the model is slow or down, the numbers in the report do not change.

## Matching logic

Two passes, then leftovers.

**Pass 1: transaction id.** IDs are trimmed and uppercased. Rows that share an id are paired in file order (first with first). Extra copies of an id that already paired are labeled `duplicate`. IDs that exist on only one side go to the leftover pool.

**Pass 2: amount and date.** Leftover rows can still pair if:

- both have a date
- currencies are missing or equal
- the comparable amount (gross, else net) differs by at most `amount_tolerance`
- the dates differ by at most `date_tolerance_days`

Candidates are sorted by date gap, then amount gap. The greedy pass takes 1:1 pairs so a row is never reused.

**Leftovers.** Settlement rows with no pair are `missing_from_ledger`. Ledger rows with no pair are `missing_from_settlement`.

Paired rows are then classified:

1. `currency` if both currencies are present and differ. No FX conversion is applied.
2. `short_paid` if settlement net (or gross) is below the ledger expected net, and a fee difference does not already explain that net gap.
3. `amount_mismatch` if gross (or an unexplained net gap) differs beyond tolerance. Overpays land here, not under `short_paid`.
4. `fee_mismatch` if fees differ and the gross still matches. A higher gateway fee that fully explains a lower net is a fee issue, not a short pay.
5. `date_mismatch` if the id paired but the dates sit outside the tolerance. Amount-and-date pairs cannot produce this label because pass 2 already required the date window.
6. `matched` if none of the above fire.

Money uses `Decimal`, quantized to cents with banker's rounding (`ROUND_HALF_EVEN`). JSON amounts are strings with two decimal places so the client does not see binary floats.

Column mapping is alias-based and case-insensitive. `amount` maps to gross unless a real `gross` column exists. `net`, `payout`, and `settled_amount` map to net. A ledger that only has sale amount plus fee still gets an implied net: `gross - fee`.

## Deterministic core plus optional LLM

The split is the main design choice.

The matcher is the product. Labels, diffs, and pairings must be repeatable in tests and explainable on a whiteboard. An LLM is a poor source of truth for "did this payout match that sale." It can still help a human read the row.

`explain.py` always writes a rule-based sentence first. If `configured_model()` finds a key (or an explicit `LITELLM_MODEL`), it sends a compact JSON payload of the already-labeled diffs and asks for 1-3 factual sentences per item. The prompt forbids invented FX rates and causes. The response must be a JSON array of `{index, explanation}`.

LiteLLM is the only vendor adapter. Default when `XAI_API_KEY` is set: `xai/grok-4.6`. OpenAI, Anthropic, Gemini, and local models work by changing env vars. The UI never sees a key.

Failure modes all degrade the same way: keep the rule sentence, set `explanation_source` to `rules`, leave `llm_used` false.

- no key
- timeout (8 seconds)
- exception
- empty or unparseable JSON
- `finish_reason` / `stop_reason` of `refusal`, `content_filter`, or `safety`
- message `refusal` field set

Only the first 30 discrepancies are sent to the model so a large file cannot stall the request.

## Design decisions and tradeoffs

**In-memory, one request.** Simple to deploy and to reason about. The cost is a hard row cap (20,000) and no incremental recon of a multi-million-row warehouse. For a portfolio product and for a finance ops person with a daily payout file, that is the right size.

**Id first, then amount+date.** Ids are the only high-confidence join. Amount+date catches "the gateway used a different reference than our books" without fuzzy string matching on descriptions, which produces silent false matches.

**Tight default amount tolerance (one cent).** Pass 2 is not "find a nearby number." It is "same amount, nearby date." One cent is the rounding unit for the money we store. Date default is two days because payout reports often lag booking date by a business day. Both are query parameters so you can show the effect in the UI without a code change.

**Primary label, not a stack of labels.** A pair can have both a fee gap and a net gap. The classifier picks one so the table stays readable. The JSON still includes `gross_diff`, `fee_diff`, and `net_diff`, so a later UI can show the rest. The tradeoff is that a short pay that also has a currency split is labeled `currency` only. That is conservative: converting money across currencies is out of scope.

**No pandas.** The engine is a few hundred lines of dataclasses. Reviewers can read it. Pandas would help with huge files and hurt the "I can defend this in an interview" story.

**Static frontend, no SPA build.** One HTML file is enough for two uploads and a table. It also means Docker and Railway only need Python.

**LLM optional, never authoritative.** The report is complete offline. That is a product requirement (an ops person at 11pm with no key still finishes the recon) and a safety requirement (a refusal or a hallucinated cause cannot hide a short pay).

## What this does not do

- Foreign exchange. Currency mismatches are flagged, not converted.
- Partial allocation (one payout covering many sales, or one sale split across payouts) beyond "pair by id, else 1:1 by amount and date."
- Three-way recon against a bank statement.
- Historical learning, vendor-name fuzzy matching, or PDF ingest.
- Persistence. Files live for the length of the request.

## Likely questions

**What happens if the LLM fails?**
The JSON report is unchanged except `explanation` stays on the rule text and `llm_used` is false. Pairing and labels do not depend on the model. A refusal stop reason is treated like any other failure, not like a successful blank explanation.

**How is the tolerance chosen?**
`0.01` is one cent after quantization. `2` days covers common settlement lag without joining unrelated equal-amount sales from last week. They are defaults, not learned parameters. Widen them on the request if your payout cycle is slower. If you set amount tolerance to `1.00`, pass 2 will join unequal amounts and you will get more false pairs. That is why the default stays tight.

**How does it scale?**
Pass 1 is a hash group by id: linear. Pass 2 is nested loops over leftovers, so roughly O(n*m) on unmatched rows. For a few thousand unmatched rows it is fine in CPython. For hundreds of thousands you would index by (currency, rounded amount, date bucket) or push the job into a worker. The upload cap exists so the web process cannot be used as a bulk warehouse tool.

**What if both files use different id namespaces?**
Pass 1 will not join them. Pass 2 still will, when amount and date line up. If they also disagree on amount, those rows stay unmatched. That is preferred to a guessed join.

**Why Decimal strings in JSON instead of numbers?**
JavaScript numbers cannot hold every cent-accurate decimal. Strings plus `quantize` keep the contract obvious: two decimal places, half-even rounding.

**Why LiteLLM instead of one vendor SDK?**
The product requirement is "any provider, including local." LiteLLM is that adapter. The default key we look for first is `XAI_API_KEY` (SpaceXAI / xAI, model `grok-4.6`) because that is the stack this project prefers. The matching core still has zero vendor dependency.

**Could the model invent a short pay?**
No. It never sees raw CSVs as the source of labels. It sees already-computed diffs and is asked to phrase them. If it returns nonsense, the UI still has the numeric columns. If it refuses, the rule sentence remains.
