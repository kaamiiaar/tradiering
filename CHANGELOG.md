# Changelog

## 0.1.0 (2026-12-08)

First public release.

- LiveKit Agents worker that answers a tradie's calls: greeting, job details, callback-number read-back, emergencies, price questions, sales calls and wrong numbers, then a text summary to the tradie.
- Text-model fallback chain with a first-token deadline, optional host hedging and a circuit breaker.
- Example bank with a BM25 pick per turn, shared, per-trade and per-business layers.
- Call-safety rules, pre-recorded fallback lines, after-call job extraction and suburb correction.
- Text-call harness (`tools/text_calls.py`), AI-caller benchmark harness (`tools/compare.py`) and a simulation lab (`lab/`).
- 314 offline tests.
