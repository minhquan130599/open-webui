# Semantic vNext – release candidate (64K)
Base: feature/tracker-evidence-vnext @ de0f1e80.

## Configuration
```env
TRACKER_CONTEXT_TOKENS=65536
TRACKER_MAX_TOKENS=8192
TRACKER_RETRY_MAX_TOKENS=12288
```
Set TRACKER_TOKENIZER_PATH to the actual local tokenizer directory if available. Extraction cache is opt-in with TRACKER_EXTRACTION_CACHE_NAMESPACE (unique deployed model/version; rotate on endpoint or failover change). Existing model/embedding configuration is retained. RapidFuzz is optional, stdlib fallback works; no reranker or additional GPU.

## Runtime changes
- Semantic progress validation: rule miss means unknown; validator checks actual scope and grounded source quote. Invalid/uncertain properties are preserved in review.
- File purpose classified by model; no keyword override. Existing per-sheet intent and chunked row extraction retained; missing row disposition requires retry/review.
- Hybrid dense + BM25 + fuzzy/RRF, scoped candidate recovery for invalid IDs, independent validation before mutation. Explicit distinct OPP codes remain a final safety guard; near codes are candidates, not automatic merges.
- Relative deadline resolver for common forms, raw conditional/range deadline field, explicit owner removals, bounded fuzzy account matching; source scope preserved.
- Negative semantic screen and prose audit, unit-level post-reducer audit, row outcomes, per-field evidence.
- Transactional event batch records in existing tracker_item table (source_type tracker_event_batch), checkpoint/delta replay with hash checks. No migration required. Existing task state remains authoritative. Not a complete append-only event-sourced engine: manual edits and archive changes are not individually replayed, rebuild checkpoints record committed state, rollback is not exposed.
- Exact extraction cache isolates channel, input, state prompt, revisions and model namespace. No caching across changed input.

## Validation and rollout
Use staging, backed-up DB, same input snapshot and model settings for baseline C and this branch. Core CI compiles tracker and executes selected pure tests, not full database/LLM integration. Run all tests in installed backend environment:
```bash
cd backend
DATA_DIR=/tmp/owui-tracker-semantic WEBUI_SECRET_KEY=test USE_SLIM_DOCKER=true PYTHONPATH=. python -m pytest open_webui/tracker/tests -q
```
Score each dry-run result using existing gold labels and eval/score.py. Use eval/trace_metrics.py on trace directories for call/token cost; compare wall time from result metadata, not summed call times. Report task precision/recall, owner, deadline, status, progress, blocker, duplicate rate, unresolved, p50/p95 and cold/incremental latency. Do not report synthetic test pass rates as live accuracy. The proposed 600-case mutation corpus, complete workbook integration, full live A/B/C/D replay and deployment are not yet verified. No production merge.

## Remaining work
Full semantic event/field coverage for arbitrary free prose, automatic resolution of every audited omission, persistent row-level extraction cache across changed workbook layouts, complete per-event archive/manual-edit history, automatic event-relative deadline updates, structured customer/project/alias catalog and UI presentation require further work and full integration testing. The implementation is deliberately conservative where identity is ambiguous.
