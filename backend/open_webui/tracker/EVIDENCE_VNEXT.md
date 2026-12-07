# Tracker evidence vNext – release candidate

Branch: feature/tracker-evidence-vnext. No cross-encoder, additional GPU or database migration required.

## Runtime path
Structured source units with revision IDs, exact structured-update fast path, atomic proposals, targeted coverage retry, evidence validation, dense + lexical BM25/RRF candidate retrieval, business identifier guards, source-versioned reducer, per-field sources, per-assignee results, milestones, idempotency fingerprints, archive reopen, review queue and batch event journal. Spreadsheet row omissions are unresolved, not implicit skip. Existing file extraction/column recognition and role resolution are retained.

## Configuration
Use the actual model context, e.g. TRACKER_CONTEXT_TOKENS=32768. TRACKER_TOKENIZER_PATH is an optional existing local Hugging Face tokenizer directory; without it, the budget is a conservative estimate. TRACKER_MAX_TOKENS=8192 is the initial output ceiling. No external rerank service. Existing LLM/embedding endpoint settings stay unchanged.

## Safety / limitations
The batch history and WorkItem fingerprints provide event audit and bounded idempotency; this is not yet a fully event-sourced database capable of arbitrary rollback of all manual edits. Structure parsing is heuristic; free prose, unusual spreadsheets, ambiguous business identities and field corrections still need LLM or review. New fields are additive in JSON state; frontend may not display all of them. Token estimate and performance need validation with deployed tokenizer/model. Raw traces and customer workbooks must not be committed.

## Verification
Run from backend in the normal installed environment:
```bash
DATA_DIR=/tmp/owui-tracker-vnext WEBUI_SECRET_KEY=test USE_SLIM_DOCKER=true PYTHONPATH=. python -m pytest open_webui/tracker/tests -q
```
Use the same channel snapshot, archive, model, embedding, workbook revisions, and concurrency for A/B/C comparisons. Measure both cold and incremental runs. Existing eval/score.py scores gold task labels. eval/trace_metrics.py reports call/token/latency counters from recorded trace files. Targets are not guarantees: task precision/recall >=95%, no silent dropped proposals in regression, <=2% duplicates, reduce actual LLM calls and end-to-end time without harming recall. Do not merge into production before regression and live benchmark pass.
