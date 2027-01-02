# V1.2.1 Routing and Result Arbitration

## Scope

V1.2.1 corrects quality-driven escalation and provider result selection without changing the V1.2 document schema or public `run_document()` interface.

## Capability-aware escalation

A quality finding maps to a required provider capability. The next provider is eligible only when its route alias advertises every capability required by the escalatable findings.

- `paddle_text_ocr` exposes text OCR and coordinates only.
- `paddle_structure` exposes the structured capabilities declared by the Paddle provider.
- `mineru_vlm` exposes the structured capabilities declared by the MinerU provider.
- Unknown or unavailable capabilities do not qualify for quality-driven escalation.
- Transport and invalid-result fallback remain independent of recognition capabilities.

`RoutePlan.fallbacks` is the executable fallback sequence. `RouteDecision.candidates` is normalized to the same sequence.

## Result arbitration

The primary result remains the default result. A fallback result is not selected merely because the provider call succeeded.

The fallback report must remove the finding that triggered escalation. The arbiter then merges only the corresponding component:

- Text: add non-duplicate text blocks without replacing existing primary text.
- Tables: add valid table structures; replace only overlapping invalid primary tables.
- Formulas: add formula blocks with usable LaTeX or raw text; replace only overlapping invalid primary formulas.
- Coordinates: fill missing/invalid primary boxes from a matched candidate block.
- Reading order: copy candidate order only when every primary text block can be matched.

If the fallback does not resolve the target finding or no safe component can be merged, retain the primary result and record the arbitration decision in the routing trace and warnings.

Provider confidence is not used as a quality score. Ground Truth remains the only source for recognition-accuracy claims.
