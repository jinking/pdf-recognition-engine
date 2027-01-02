# PDF Recognition Engine V1.2 Benchmark Report

- Benchmark version: `1.2.0`
- Generated: `2027-01-02T07:35:45.253649Z`
- Samples: 10
- Modes: native_only, paddle_only, mineru_only, smart_routing

## Metric matrix (pooled over samples with applicable ground truth)

| Metric | native_only | paddle_only | mineru_only | smart_routing |
| --- | --- | --- | --- | --- |
| Text CER | 0.6855 | 0.7053 | 0.3451 | 0.6391 |
| Text completeness | 0.4945 | 0.5349 | 0.6958 | 0.6615 |
| WER | 0.7706 | 0.8689 | 0.4282 | 0.7449 |
| Numeric field accuracy | 0.5849 | 0.7807 | 0.3003 | 0.4073 |
| Table row accuracy | 0.0000 | 0.0000 | 1.0000 | 0.6667 |
| Table cell accuracy | 0.0000 | 0.0000 | 0.5351 | 0.3596 |
| Table cell position | 0.0000 | 0.0000 | 0.5088 | 0.3596 |
| Formula exact match | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Formula structure error | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Reading order pairwise | 0.7634 | 0.6876 | 1.0000 | 0.7696 |
| Reading order standard | 0.8620 | 0.7760 | 1.0000 | 0.8981 |
| BBox F1 | 0.3324 | 0.2357 | 0.2343 | 0.3221 |
| BBox mean IoU | 0.9933 | 0.6817 | 0.8395 | 0.8662 |
| Out-of-bounds rate | 0.0000 | 0.0000 | 0.0000 | 0.0000 |
| Page seconds | 2.5188 | 30.5352 | 22.7670 | 24.1027 |
| Provider calls | 0 | 31 | 31 | 38 |
| Escalations | 0 | 0 | 0 | 15 |
| API cost | 0.0000 | — | — | — |

## Answers to benchmark questions

- **Best text engine**: mineru_only (cer=0.3451)
- **Best table engine**: mineru_only (cell_recognition_accuracy=0.5351)
- **Best formula engine**: native_only (exact_match_rate=0.0000)
- **Best reading_order engine**: mineru_only (pairwise_order_accuracy=1.0000)

### Smart routing vs best single engine

- text: smart=0.6391 best single=mineru_only (0.3451), advantage=-0.2940
- table: smart=0.3596 best single=mineru_only (0.5351), advantage=-0.1754
- formula: smart=0.0000 best single=native_only (0.0000), advantage=0.0000
- reading_order: smart=0.7696 best single=mineru_only (1.0000), advantage=-0.2304
- coordinate: smart=0.3221 best single=native_only (0.3324), advantage=-0.0102

### Cost and time

```json
{
  "smart_routing": {
    "page_seconds": 24.102679967741935,
    "provider_calls": 38,
    "api_cost": null,
    "cost_known": false,
    "escalation_count": 15
  },
  "single_engine": {
    "native_only": {
      "page_seconds": 2.518806225806452,
      "provider_calls": 0,
      "api_cost": 0.0,
      "cost_known": true
    },
    "paddle_only": {
      "page_seconds": 30.53520512903226,
      "provider_calls": 31,
      "api_cost": null,
      "cost_known": false
    },
    "mineru_only": {
      "page_seconds": 22.76699706451613,
      "provider_calls": 31,
      "api_cost": null,
      "cost_known": false
    }
  }
}
```

### Pages needing review

- OCR-001 (smart_routing): pages 2, 4
- OCR-002 (smart_routing): pages 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12
- OCR-003 (smart_routing): pages 1
- OCR-004 (smart_routing): pages 1, 2
- OCR-005 (smart_routing): pages 1
- OCR-006 (smart_routing): pages 1
- OCR-007 (smart_routing): pages 2
- OCR-010 (smart_routing): pages 1

### Ground truth limitations

- OCR-001: status=unavailable, scoring=not_available — page geometry and page images are provided (raw_sources/original_images/01_scan/); text, layout, table and formula reference answers are missing and must be transcribed by a human

### Method notes

- **text**: normalized (NFC, whitespace-collapsed) Levenshtein CER; WER on whitespace tokens; text completeness from matched reference characters
- **numeric**: date/amount/identifier regex tokens extracted from reference text blocks and matched against predicted text tokens
- **table**: reference HTML table grids (rowspan/colspan expanded) compared with predicted table grids; row/column counts, cell text, cell position, structural completeness
- **formula**: reference LaTeX compared with predicted formula LaTeX on bbox-matched formula blocks; normalized whitespace and $ delimiters
- **reading_order**: bbox-matched blocks: adjacent reference pairs preserved (standard) and all-pairs concordance (pairwise)
- **coordinate**: type-agnostic greedy one-to-one bbox IoU >= 0.5 matching; out-of-bounds measured against page bounds
- **performance**: wall clock seconds per document/page, provider (non-native) attempt calls, API cost when reported by providers, escalation count, cache hits

Provider confidence values are never treated as recognition accuracy; every metric is computed against supplied annotations. Missing annotations are reported as not_available.
