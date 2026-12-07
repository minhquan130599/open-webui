# Tracker evidence vNext – compatibility phase 1

Base: feature/tracker-batch. No reranker, new model, or database migration required.

This patch preserves the existing API and state format. It recovers orphaned update IDs only from unique literal task-title evidence, sends unresolved updates to the existing review list, adds deadline correction with quote/date validation, preserves more fields in second look, and guards explicit status/progress conflicts and partial self-completion. It also improves explicit merges and prompts for Markdown tables, milestone grouping, and coverage.

This is not a full event-sourced tracker yet. The next phase needs a persisted event store, stable source-unit identifiers and row-level coverage, full timestamp/field-level provenance, unified reducer and lifecycle, scoped per-assignee state, structured milestones and dates, and replay against both cold and incremental fixtures. Existing day-level versioning and normal model validation still apply. The synthetic regression tests do not establish live model accuracy. Never commit raw private traces or workbook data.

Run in the project's normal backend test environment:
```bash
PYTHONPATH=backend pytest backend/open_webui/tracker/tests -q
```

Compare with the same model, seed, archive, input messages and workbook versions; record unresolved events, task recall, field accuracy and latency. Do not deploy or merge before regression results are reviewed.
