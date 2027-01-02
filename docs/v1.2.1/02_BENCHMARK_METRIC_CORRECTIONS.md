# V1.2.1 Benchmark Metric Corrections

- Numeric fields now report token-level precision, recall and F1. The legacy `numeric_field_accuracy` key remains as a deprecated alias of recall.
- Formula references with LaTeX that have no matched prediction count as missing and as structure errors.
- Reading-order pairwise accuracy uses every annotated reference block in its denominator. Block-match coverage is reported separately.
- Table-to-prediction matching is one-to-one. A predicted table cannot satisfy multiple Ground Truth tables.
- Equal scores do not produce a unique best-engine label. Tied formula scores of zero are reported as non-discriminating.
- Missing or insufficient annotations remain `not_available`; no score is inferred from provider confidence.
