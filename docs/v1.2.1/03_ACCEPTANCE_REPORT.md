# V1.2.1 Independent Acceptance Report

Date: 2027-01-02

Benchmark version: 1.2.1  
Routing rules version: 1.5.0

## Scope

This report covers the targeted remediation stacked on V1.2 PR #3:

- Capability-aware quality escalation.
- Conservative fallback-result arbitration.
- Benchmark denominator and matching corrections.
- Regression coverage for the corrected behavior.

It does not claim a recognition-quality improvement.

## Code changes

1. Quality findings map to required provider capabilities. A quality-driven fallback is eligible only when the candidate route explicitly advertises every required capability.
2. `paddle_text_ocr` is restricted to text OCR, coordinates and region provenance. It is not treated as a table, formula or reading-order engine.
3. Preflight formula/table/reading-order signals keep `paddle_structure` in the candidate sequence.
4. `RouteDecision.candidates` is normalized to the executable `RoutePlan.fallbacks`.
5. A successful fallback no longer overwrites the primary result automatically.
6. The arbiter merges only the component related to the resolved finding. Existing primary text is retained.
7. Region provenance and coordinate repairs use matched candidate blocks and remapped region IDs.
8. Unresolved fallback findings or unsafe merges retain the primary result and record the arbitration reason.

## Benchmark corrections

- Numeric fields report precision, recall and F1. `numeric_field_accuracy` remains as a deprecated compatibility alias for recall.
- A Ground Truth formula with LaTeX and no matched prediction counts as missing and as a structure error.
- Reading-order pairwise accuracy includes all annotated reference blocks in its denominator. Block-match coverage is reported separately.
- Ground Truth table matching is one-to-one. A predicted table cannot satisfy multiple reference tables.

## CI and regression tests

GitHub Actions run: `53273697204`

| Check | Python 3.11 | Python 3.12 |
|---|---:|---:|
| Ruff | Pass | Pass |
| Full pytest | 224 passed, 10 skipped | 224 passed, 10 skipped |
| Mandatory provider fixture replay | Pass | Pass |
| Fixture integrity | Pass | Pass |
| Schema validation | Pass | Pass |
| Distribution build | Pass | Pass |

The 10 skipped tests are the existing P0 audit-evidence tests. They were not deleted or relaxed.

## Real-provider Benchmark status

**Not rerun in this environment.**

The original PR #3 report and `sample-results/` contain summarized per-page outcomes, not the raw page/block outputs needed to rescore with the corrected matching and denominator rules. The 230 MB `runs/` evidence and the local OCR test dataset are not committed. GitHub CI has no live PaddleOCR/MinerU credentials.

Therefore:

- The corrected metric code is covered by deterministic unit tests, including tied-engine ranking and the V1.2.1 report version.
- The existing real-provider scores must not be copied forward as V1.2.1 scores.
- Equal formula scores of zero are reported as a tie, not as a best-engine ranking.
- No claim is made that smart routing now exceeds MinerU-only.
- Provider API cost remains unknown until reconciled with billing/usage records.
- Ground Truth gaps remain unchanged.

## Required local acceptance before production merge

Run the full four-mode benchmark against the same 10-sample, 31-page dataset using the updated scorer. Preserve raw run outputs and record dataset/GT hashes. Compare:

1. smart-routing text CER, WER, text completeness and numeric precision/recall/F1;
2. table cell recognition and structure completeness;
3. formula exact match, missing and structure-error counts;
4. reading-order pairwise accuracy and block-match coverage;
5. provider calls, escalations, actual cost-known status and pages needing review.

The acceptance decision must compare smart routing against the best single engine by capability. A single weighted score must not hide regressions in text, table, formula or reading order.

## GitHub state

- PR #4 is stacked on PR #3 and targets `feat/v1.2-quality-routing`.
- PR #3 still targets `main`.
- PR #2 remains untouched.
- No changes were made directly to `main`.
- Neither PR has been merged.
